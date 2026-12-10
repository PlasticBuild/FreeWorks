# SPDX-License-Identifier: LGPL-2.1-or-later
"""Append a mate record to Config-0-MatesList without SOLIDWORKS (the walker in archive.py, run forwards).

SOLIDWORKS puts an added mate at the end of MatesList (sw-mates-03 delmate-coin2: Coincident2 re-added after
GearMate1). A record copied from a mate of the same file family is written again at the end:
  * a class the target already declared is written as its tag; one it never declared is declared again,
  * every object in the record takes the next free index of the target,
  * a reference to an object inside the record follows it; a reference to an object written before the
    record must name an object the target has at the same index (true for a record of the same file, and for
    the file it was deleted from when the deletion came after that object), else the copy is refused.
"""

import struct

from . import archive as A


def _span(ml, mates, name):
    starts = A.mate_starts(ml, mates)
    order = sorted(starts)
    hit = [m for m in mates if m[0] == name]
    if len(hit) != 1:
        raise A.ArchiveError("mate %s is not in MatesList once" % name)
    a = [p for p in order if p <= hit[0][2]][-1]
    later = [p for p in order if p > a]
    return a, (later[0] if later else len(ml)), starts


def record(ml, mates, name):
    """(events, names, a, b, base) of mate `name`'s record in a MatesList."""
    base = struct.unpack_from("<I", ml, 0)[0] - 1
    a, b, starts = _span(ml, mates, name)
    ev, names = A.events(ml, 6, base, starts)
    return ev, names, a, b, base


def append(target, t_mates, source, s_mates, name):
    """target MatesList with a copy of `name`'s record from source appended. Returns bytes."""
    t_base = struct.unpack_from("<I", target, 0)[0] - 1
    count = struct.unpack_from("<H", target, 4)[0]
    if count != len(t_mates):
        raise A.ArchiveError("MatesList lists %d mates but the roster has %d" % (count, len(t_mates)))
    t_ev, t_names = A.events(target, 6, t_base, A.mate_starts(target, t_mates))
    A._check_identity(target, 6, t_base, A.mate_starts(target, t_mates))
    s_ev, s_names, a, b, s_base = record(source, s_mates, name)
    if s_base != t_base:
        raise A.ArchiveError("the two lists start from different object maps")
    t_inv = {v: k for k, v in t_names.items() if v}
    counter = max([e[4] for e in t_ev if e[2] != "REF"] + [t_base])
    inside = [e for e in s_ev if a <= e[0] < b]
    first_obj = min((e[4] for e in inside if e[2] != "REF"), default=None)
    cls_map, obj_map = {}, {}
    out = bytearray()
    pos = a
    for e in inside:
        p = e[0]
        out += source[pos:p]
        pos = p + e[1]
        if e[2] == "REF":
            r = e[3]
            if r in obj_map:
                out += struct.pack("<H", obj_map[r])
            elif first_obj is not None and r < first_obj and r <= counter:
                out += struct.pack("<H", r)
            else:
                raise A.ArchiveError("object %#x is referenced from the copied mate but is not shared" % r)
            continue
        k = e[3]
        nm = s_names.get(k)
        if k <= s_base:
            tk = k
        elif k in cls_map:
            tk = cls_map[k]
        elif nm in t_inv:
            tk = t_inv[nm]
        else:
            tk = None
        if tk is None:
            counter += 1
            tk = cls_map[k] = counter
            enc = nm.encode("ascii")
            out += A._NEW_CLASS + struct.pack("<H", len(enc)) + enc
        else:
            cls_map[k] = tk
            out += struct.pack("<H", 0x8000 | tk)
        counter += 1
        obj_map[e[4]] = counter
    out += source[pos:b]
    new = bytearray(target) + out
    struct.pack_into("<H", new, 4, count + 1)
    return bytes(new)


def _cstrings(buf):
    q, out = 0, []
    while True:
        q = buf.find(b"\xff\xfe\xff", q)
        if q < 0 or buf[q + 3] == 0xFF:
            return out
        n = buf[q + 3]
        out.append(buf[q + 4:q + 4 + 2 * n].decode("utf-16-le"))
        q += 4 + 2 * n


def insert_roster(bc, entry, name, new_id=None, label=None):
    """SwDocContentMgrInfo with a roster entry (bytes of one moBCMate_c entry, as _roster bounds it) added after
    the last one. Every object after it moves up by one; classes are not touched (moBCMate_c is declared by the
    first entry). The entry's name CString and its id (the u32 that ends it) are set."""
    ev, ms, rows = A._roster(bc)
    if not rows:
        raise A.ArchiveError("the roster has no mate to copy the layout from")
    if any(r[0] == name for r in rows):
        raise A.ArchiveError("a mate named %s is already in the roster" % name)
    for (_, _, end), (_, nxt, _) in zip(rows, rows[1:]):
        if end != nxt:
            raise A.ArchiveError("roster entries are not back to back")
    A._check_identity(bc, 0, 0)
    names = A.events(bc, 0, 0)[1]
    mate_cls = next(k for k, v in names.items() if v == "moBCMate_c")
    if struct.unpack_from("<H", entry, 0)[0] != 0x8000 | mate_cls:
        raise A.ArchiveError("the roster entry to copy does not start with a mate tag")
    old = _cstrings(entry)
    entry = bytearray(_set_cstring(entry, 1, name))
    if label is None and len(old) > 3 and old[3].startswith(old[1] + " "):
        label = name + old[3][len(old[1]):]            # "Coincident2 (MkBase<1>,MkPin<2>)"
    if label is not None:
        entry = bytearray(_set_cstring(entry, 3, label))
    if new_id is not None:
        struct.pack_into("<I", entry, len(entry) - 4, new_id)
    at = rows[-1][2]
    before = [e for e in ev if e[0] < at and e[2] != "REF"]
    pivot = max(e[4] for e in before)          # objects above this index move up by one
    out = bytearray(bc[:at]) + entry
    pos = at
    for e in ev:
        if e[0] < at:
            continue
        out += bc[pos:e[0]]
        pos = e[0] + e[1]
        if e[2] == "DECL":
            out += bc[e[0]:pos]                # a declaration carries no index
        elif e[2] == "NEW":
            k = e[3]
            out += struct.pack("<H", 0x8000 | (k + 1 if k > pivot else k))
        else:
            r = e[3]
            out += struct.pack("<H", r + 1 if r > pivot else r)
    out += bc[pos:]
    cnt_at = ms[0] - 2
    struct.pack_into("<H", out, cnt_at, struct.unpack_from("<H", out, cnt_at)[0] + 1)
    return bytes(out)


def _set_cstring(buf, index, text):
    """buf with its index-th UTF-16 CString (ff fe ff, u8 length, chars) replaced by text."""
    q = 0
    for i in range(index + 1):
        q = buf.find(b"\xff\xfe\xff", q)
        if q < 0:
            raise A.ArchiveError("the entry has no string %d" % index)
        n = buf[q + 3]
        if i == index:
            enc = text.encode("utf-16-le")
            if len(text) > 254:
                raise A.ArchiveError("name too long")
            return bytes(buf[:q + 3]) + bytes([len(text)]) + enc + bytes(buf[q + 4 + 2 * n:])
        q += 4 + 2 * n
    raise A.ArchiveError("the entry has no string %d" % index)


def roster_entry(bc, name):
    _ev, _ms, rows = A._roster(bc)
    hit = [r for r in rows if r[0] == name]
    if len(hit) != 1:
        raise A.ArchiveError("mate %s is listed %d times in the roster" % (name, len(hit)))
    return bc[hit[0][1]:hit[0][2]]


def set_header(ml, at, name, new_id, flag=1):
    """The mate record starting at `at` (its class tag) renamed and given id new_id. Layout after the tag and a u16:
    name CString (ff fe ff, u8 length, UTF-16), then a byte, a flag byte (0 on a mate SOLIDWORKS just added,
    sw-mates-03 re-add), 5 bytes, and the u32 id at name end + 8 (Width1, Coincident2, GearMate1 alike)."""
    ml = bytearray(ml)
    q = at + 4
    if ml[q:q + 3] != b"\xff\xfe\xff":
        raise A.ArchiveError("the mate record has no name where expected")
    n = ml[q + 3]
    if len(name) > 254:
        raise A.ArchiveError("name too long")
    ml[q + 3:q + 4 + 2 * n] = bytes([len(name)]) + name.encode("utf-16-le")
    end = q + 4 + 2 * len(name)
    ml[end + 1] = flag      # 1 on SOLIDWORKS's own new mate (sw-mates-14), 0 on a re-added one (sw-mates-03)
    struct.pack_into("<I", ml, end + 8, new_id)
    return bytes(ml)


_REF_W = ("moPlaneRef_w", "moCylinderRef_w", "moLineRef_w", "moTempAxisRef_w", "moPointRef_w", "moConeRef_w",
          "moSphereRef_w", "moCircleRef_w")


def sections(ml, mates, name):
    """(header span, [cache span per side], [topology span per side]) of a mate record whose body is only its
    sides: k geometry caches, then k face references (sw-mates-03 Coincident1/2, Width1). None when the record
    holds more (a dimension), since where that starts is not known."""
    ev, names, a, b, base = record(ml, mates, name)
    inside = [e for e in ev if a <= e[0] < b]
    if any(e[2] != "REF" and (names.get(e[3]) or "").endswith(("Dim_c", "Parameter_c")) and "Mate" not in
           (names.get(e[3]) or "") for e in inside):
        return None
    refs = [e[0] for e in inside if e[2] != "REF" and names.get(e[3]) in _REF_W]
    if not refs or len(refs) % 2:
        return None
    k = len(refs) // 2
    bounds = refs + [b]
    spans = [(bounds[i], bounds[i + 1]) for i in range(2 * k)]
    return (a, refs[0]), spans[:k], spans[k:]


TRAILER = 24        # a record's closing bytes, after its last side's face data: 16 zero bytes, then two empty CStrings


def tail(ml, mates, name, side):
    """The span of a side's tail in mate `name`: the bytes after its last face reference (that reference's
    12 bytes stay with the face part) to the end of its topology span. It holds the face's own data (box, the
    mate's point on it) and, at entity_fields(), the mate id, an entity number and the side index; the record's
    last side also carries the record's closing TRAILER bytes (sw-mates-14, SOLIDWORKS's own Coincident3)."""
    sec = sections(ml, mates, name)
    if sec is None:
        return None
    ev, _names, a, b, _base = record(ml, mates, name)
    x, y = sec[2][side]
    refs = [e[0] for e in ev if x <= e[0] < y and e[2] == "REF"]
    if not refs or refs[-1] + 14 > y:
        return None
    return refs[-1] + 14, y


def entity_fields(buf, mate_id, side):
    """Offset of (u32 mate id, u32 entity number, u32 side index) in a side's tail bytes, or None. The three are
    followed by a small u32 (2 after a Coincident's or Concentric's face, 1 after a Parallel's; MECH, plunger).
    A face with more data before it (plunger: a cylinder side, a later side) puts them further on than 240."""
    hits = [k for k in range(0, len(buf) - 15)
            if struct.unpack_from("<III", buf, k)[0] == mate_id and struct.unpack_from("<III", buf, k)[2] == side
            and struct.unpack_from("<III", buf, k)[1] < 100000 and 0 < struct.unpack_from("<I", buf, k + 12)[0] < 16]
    return hits[0] if len(hits) == 1 else None


CLOSE = b"\x00" * 16 + b"\xff\xfe\xff\x00\xff\xfe\xff\x00"


def closing_at(buf):
    """Where a record's last side's closing bytes start in its tail: the TRAILER, then what the mate type adds
    after it (a Concentric: 8 more bytes, 00000000 ffffffff; plunger). None when it holds none."""
    k = buf.rfind(CLOSE)
    return k if k >= 0 and len(buf) - k - TRAILER <= 64 else None


def is_trailer(buf):
    return len(buf) >= TRAILER and buf[-TRAILER:] == b"\x00" * 16 + b"\xff\xfe\xff\x00\xff\xfe\xff\x00"


def _header_strings(b):
    out, k = [], 0
    while True:
        k = b.find(b"\xff\xfe\xff", k)
        if k < 0 or k + 4 > len(b):
            return out
        n = b[k + 3]
        try:
            text = b[k + 4:k + 4 + 2 * n].decode("utf-16-le") if n else ""
        except UnicodeDecodeError:
            text = None
        if text is not None and k + 4 + 2 * n <= len(b):
            out.append((k, k + 4 + 2 * n, text))
            k += 4 + 2 * n
        else:
            k += 3


def header_next(mh):
    """(offset, value) of the model's next feature id in Config-N-ModelHeader, or None. Its history list ends
    with the newest feature's name, then 4 bytes and this u32: 38 after GearMate1 (37) in MECH; SOLIDWORKS's
    own new Coincident3 got 39 and left 40 there (sw-mates-14)."""
    cs = _header_strings(mh)
    hist = [i for i, c in enumerate(cs) if c[2] in ("Created", "Modified")]
    if not hist or hist[-1] + 1 >= len(cs):
        return None
    end = cs[hist[-1] + 1][1]
    if end + 8 > len(mh):
        return None
    return end + 4, struct.unpack_from("<I", mh, end + 4)[0]


def next_entity(ml, mates, ids):
    """The entity number for a new mate's first side. Each mate side holds one (MECH: Width1 0-3, Coincident1
    4-5, Coincident2 6-7, GearMate1 8-9), and SOLIDWORKS's own new Coincident3 took 10 and 11 (sw-mates-14):
    one above the highest number read, or the count of all mate sides when that is more (a mate whose sides
    can't be split, such as a Gear, is counted as two)."""
    best, total = -1, 0
    for name, _cls, _off in mates:
        sec = sections(ml, mates, name)
        if sec is None or name not in ids:
            total += 2
            continue
        total += len(sec[2])
        for k in range(len(sec[2])):
            sp = tail(ml, mates, name, k)
            if sp is None:
                continue
            buf = ml[sp[0]:sp[1]]
            o = entity_fields(buf, ids[name], k)
            if o is not None:
                best = max(best, struct.unpack_from("<I", buf, o + 4)[0])
    return max(best + 1, total)


def cache_end(ml, span):
    """Offset where a face cache's closing bytes start: after its last 1.0 (f03f), only zeros then a u32
    count (the cache's place in its record: the first cache ends 25 zeros and 1, the last 27 zeros and 2;
    sw-mates-16: a first cache taken from a mate's last one kept 27 zeros and 2, and SOLIDWORKS listed no
    mates). None when the span does not end that way."""
    a, b = span
    if b - a < 12 or not 0 < struct.unpack_from("<I", ml, b - 4)[0] < 16:
        return None
    # after the cache's last value (a Coincident's 1.0, f03f; a Concentric's radius), only zeros and the place:
    # a Concentric's first cache ends 2 zeros and 1, its last 4 zeros and 2 (plunger)
    k = b - 4
    while k > a and ml[k - 1] == 0:
        k -= 1
    if k <= a or b - 4 - k > 60 or ml[k - 1] & 0x7F not in (0x3E, 0x3F, 0x40):
        return None             # the last value must close as a double near 1 (1.0, or a radius in metres)
    return k


def compose(ml, mates, header, caches, topos, tails=None, cache_ends=None):
    """ml with a new mate record appended: header span, then each cache span, then each topology span, all
    taken from records of the same list. Every object these spans write is written again with a new index;
    a reference to an object outside them keeps its index (the object stays where it is). tails, when given,
    holds one bytes value per side: that side's topology is its face part (to its tail(), which must hold
    no object) followed by these bytes. cache_ends, when given, holds one bytes value per cache: the cache's
    closing bytes (from cache_end(), which must hold no object) are replaced by these."""
    if tails is not None:
        ev0, _n = A.events(ml, 6, struct.unpack_from("<I", ml, 0)[0] - 1, A.mate_starts(ml, mates))
        cut = []
        for (x, y) in topos:
            refs = [e[0] for e in ev0 if x <= e[0] < y and e[2] == "REF"]
            if not refs or any(e for e in ev0 if refs[-1] < e[0] < y):
                raise A.ArchiveError("a side's tail holds objects; it can't be replaced")
            cut.append((x, refs[-1] + 14))
        topos = cut
    base = struct.unpack_from("<I", ml, 0)[0] - 1
    count = struct.unpack_from("<H", ml, 4)[0]
    if count != len(mates):
        raise A.ArchiveError("MatesList lists %d mates but the roster has %d" % (count, len(mates)))
    starts = A.mate_starts(ml, mates)
    A._check_identity(ml, 6, base, starts)
    ev, names = A.events(ml, 6, base, starts)
    counter = max([e[4] for e in ev if e[2] != "REF"] + [base])
    obj_map = {}
    out = bytearray()
    spans = [header] + list(caches) + list(topos)
    inside = lambda p: any(a <= p < b for a, b in spans)
    # An object other mates also point at (a component's moExtObject_c) is written once, where it first
    # appears; the new record points at it as SOLIDWORKS' own copies do, instead of writing a second one
    # (sw-mates-11: a second moExtObject_c made SOLIDWORKS list no mates at all).
    shared = {}
    for e in ev:
        if e[2] == "REF" and not inside(e[0]) and e[3] not in shared:
            shared[e[3]] = e[0]
    tail_of = dict(zip(range(1 + len(caches), len(spans)), tails or ()))
    end_of = {}
    for k, val in enumerate(cache_ends or ()):
        a, b = caches[k]
        cut = cache_end(ml, (a, b))
        if cut is None or any(e for e in ev if cut <= e[0] < b):
            raise A.ArchiveError("a face cache does not close as expected")
        end_of[1 + k] = (cut, val)
    for k, (a, b) in enumerate(spans):
        pos = a
        for e in ev:
            if not a <= e[0] < b or e[0] < pos:
                continue
            out += ml[pos:e[0]]
            pos = e[0] + e[1]
            if e[2] == "REF":
                out += struct.pack("<H", obj_map.get(e[3], e[3]))
                continue
            if e[4] in shared:
                # a component's file reference: its end read from its own layout. The old guess (the bytes after
                # its first reference elsewhere) ran into the next objects when its first writer was the file's
                # first mate (plunger Concentric1: sw-mates-23/25/27/28 listed no mates at all)
                if names.get(e[3]) == "moExtObject_c":
                    t = A.ext_object_end(ml, e[0] + e[1])
                else:
                    _s, t = A._extent(ml, ev, e[4], shared[e[4]])
                if t > b:
                    raise A.ArchiveError("a shared object runs past the part of the record copied")
                out += struct.pack("<H", e[4])
                pos = t
                continue
            out += struct.pack("<H", 0x8000 | e[3])      # DECL in the source: the class exists, use its tag
            counter += 1
            obj_map[e[4]] = counter
        if k in end_of:
            out += ml[pos:end_of[k][0]] + end_of[k][1]
        else:
            out += ml[pos:b]
        if k in tail_of:
            out += tail_of[k]
    new = bytearray(ml) + out
    struct.pack_into("<H", new, 4, count + 1)
    return bytes(new), len(ml)


def set_align(ml, at, name, code, version=17000):
    """The alignment u16 of the record at `at` (its tag) whose name is `name` (reader._header layout)."""
    ml = bytearray(ml)
    ne = at + 4 + 4 + 2 * len(name)
    if struct.unpack_from("<I", ml, ne + 40)[0] == 0x65 and ml[ne + 44] == 1:
        raise A.ArchiveError("the template mate carries a message; its alignment can't be placed")
    k = ne + (163 if version >= 17000 else 159)
    if struct.unpack_from("<H", ml, k + 2)[0] != 1:
        raise A.ArchiveError("the alignment field is not where expected")
    struct.pack_into("<H", ml, k, code)
    return bytes(ml)
