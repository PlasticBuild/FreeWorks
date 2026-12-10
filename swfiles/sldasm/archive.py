# SPDX-License-Identifier: LGPL-2.1-or-later
"""Object-map walker for the MFC-style archives in SOLIDWORKS assembly streams.

An archive numbers classes and objects with one counter:
  * a new class:  ff ff, schema u16, name length u16, ASCII name. The class takes the next index and its
    first object takes the one after.
  * an object of a class already seen: u16 0x8000 | class index. It takes the next index.
  * an earlier object written again: its plain u16 index. These are found only at object slots this module
    knows (_SLOTS), because nothing else marks them.

Config-0-MatesList starts with u32 "next free index" (its map is preloaded from an earlier archive) and the
u16 mate count. SwDocContentMgrInfo starts its own archive at 0.

To delete a span (one mate), everything after it is written again:
  * a class whose declaration was in the span is declared at its first later use,
  * an object that was in the span and is referenced later is written again, verbatim, at that reference
    (SOLIDWORKS does the same thing),
  * every later class tag and object reference is renumbered.
This matches SOLIDWORKS's own delete of the first, middle and last mate of the sw-mates-01 captures, except
for save stamps (see sldasm-050/DECODE-SW-MATES-01.md).
"""

import os
import re
import struct

_NEW_CLASS = b"\xff\xff\x01\x00"
# (class name, offset after its tag) where an object reference can sit instead of a new object
_SLOTS = frozenset({("moFR_c", 0)})


class ArchiveError(ValueError):
    pass


def _scan(d, start, base, skip=frozenset()):
    """Events [pos, length, kind, class index, object index]; kind DECL or NEW. Returns (events, names).
    skip: positions known not to hold a tag."""
    names = {n: None for n in range(1, base + 1)}       # preloaded classes: index known, name not
    c, ev, i, end = base, [], start, len(d)
    while i < end - 1:
        if d[i:i + 4] == _NEW_CLASS and i + 6 <= end:
            n = struct.unpack_from("<H", d, i + 4)[0]
            name = d[i + 6:i + 6 + n]
            if n and len(name) == n and all(48 <= x < 123 for x in name):
                c += 1
                names[c] = name.decode("ascii")
                ev.append([i, 6 + n, "DECL", c, c + 1])
                c += 1
                i += 6 + n
                continue
        v = struct.unpack_from("<H", d, i)[0]
        if v & 0x8000 and v != 0xFFFF and (v & 0x7FFF) in names and i not in skip:
            k = v & 0x7FFF
            if k <= base and i + 3 <= end:
                # a preloaded class tag can be a double's top byte ("f0 3f 80 81"); a tag of a class declared
                # in this stream one byte later wins
                w = struct.unpack_from("<H", d, i + 1)[0]
                if w & 0x8000 and base < (w & 0x7FFF) <= c:
                    i += 1
                    continue
            c += 1
            ev.append([i, 2, "NEW", k, c])
            i += 2
            continue
        i += 1
    return ev, names


def _double_like(d, i):
    """True when d[i] reads as the top byte of an ordinary double ending there."""
    if i < 7:
        return False
    x = struct.unpack_from("<d", d, i - 7)[0]
    return x == x and 1e-9 < abs(x) < 1e9


# Realigning a map that does not line up (below) is off until SOLIDWORKS has opened files deleted that way
# (sw-mates-09: blade shaft, UJoint). FW_SLDASM_REALIGN=1 turns it on.
REALIGN = os.environ.get("FW_SLDASM_REALIGN") == "1"
# A mate delete that must write a component's file reference again (its first writer is the deleted mate) reads
# where it ends from its own layout instead of the old guess, which runs into the next objects (the cause of
# sw-mates-23..28's "no mates"). Off until SOLIDWORKS has opened such deletes: FW_SLDASM_EXT_LAYOUT=1 turns it on.
EXT_LAYOUT = os.environ.get("FW_SLDASM_EXT_LAYOUT") == "1"


def _checked_scan(d, start, base, checkpoints):
    try:
        return _checked_scan1(d, start, base, checkpoints, frozenset())
    except ArchiveError as first:
        if not REALIGN:
            raise
        ev, _names = _scan(d, start, base)
        inside = frozenset(e[0] for e in ev if e[2] == "NEW" and e[3] <= base and e[0] not in checkpoints
                           and _in_doubles(d, e[0]))
        if inside:
            try:
                return _checked_scan1(d, start, base, checkpoints, inside)
            except ArchiveError:
                pass
        skip = _realign(d, start, base, checkpoints)
        if skip is None:
            raise first
        return _checked_scan1(d, start, base, checkpoints, skip)


def _lined_up(ev, names, checkpoints):
    at = {e[0]: e for e in ev}
    return all(at.get(p) is not None and names.get(at[p][3]) == c for p, c in checkpoints.items())


def _plain_double(d, j):
    if j < 0 or j + 8 > len(d):
        return False
    x = struct.unpack_from("<d", d, j)[0]
    return x == x and 1e-6 < abs(x) < 1e6


def _in_doubles(d, i):
    """True when the two bytes at i lie inside a double that sits in a run of doubles (hydraulic assembly:
    "84a7432f4daf983f 071781828023ec3f 90c2f5285c8ff6bf" holds "17 81" and "82 80")."""
    for j in range(i - 6, i + 1):
        if _plain_double(d, j) and (_plain_double(d, j - 8) or _plain_double(d, j + 8)):
            return True
    return False


def _realign(d, start, base, checkpoints, rounds=8):
    """Positions to skip so that every checkpoint lines up, else None.

    A preloaded class tag read inside a double (blade shaft: "bf 80" in a coordinate) takes an index that
    SOLIDWORKS never gave, and every class declared after it is numbered one too high: their later tags read as
    plain numbers and are lost too, so the count drifts the other way and no single drop fixes it. Each round
    drops the one double-like preloaded tag that lets the most tags be read; the walk is kept only when every
    checkpoint then lines up."""
    ev, names = _scan(d, start, base)
    inside = frozenset(e[0] for e in ev if e[2] == "NEW" and e[3] <= base and e[0] not in checkpoints
                       and _in_doubles(d, e[0]))
    if inside:
        ev2, names2 = _scan(d, start, base, inside)
        if _lined_up(ev2, names2, checkpoints):
            return inside
    skip = frozenset()
    for _ in range(rounds):
        if _lined_up(ev, names, checkpoints):
            return skip
        best = None
        for e in ev:
            if e[2] != "NEW" or e[3] > base or e[0] in checkpoints or not _double_like(d, e[0]):
                continue
            ev2, names2 = _scan(d, start, base, skip | {e[0]})
            if best is None or len(ev2) > best[0]:
                best = (len(ev2), e[0], ev2, names2)
        if best is None or best[0] <= len(ev):
            return None
        skip = skip | {best[1]}
        ev, names = best[2], best[3]
    return skip if _lined_up(ev, names, checkpoints) else None


def _checked_scan1(d, start, base, checkpoints, skip0):
    """_scan, then drop tags of preloaded classes until every checkpoint ({position: class name}) reads as an
    object of that class. Tags inside doubles go first. When that is not enough, the last preloaded tags before
    the checkpoint go: which ones does not change any class index after it, only the object indices inside
    that stretch, so the result is refused if any object reference points into such a stretch."""
    skip, loose = set(skip0), []
    for _ in range(256):
        ev, names = _scan(d, start, base, frozenset(skip))
        at = {e[0]: e for e in ev}
        bad = None
        for pos in sorted(checkpoints):
            e = at.get(pos)
            if e is None or names.get(e[3]) != checkpoints[pos]:
                bad = pos
                break
        if bad is None:
            if loose:
                _check_loose(d, ev, names, loose)
            return ev, names
        e = at.get(bad)
        inv = {v: k for k, v in names.items() if v}
        want = inv.get(checkpoints[bad])
        raw = struct.unpack_from("<H", d, bad)[0]
        drift = None
        if want is not None and (e is None or e[2] == "NEW") and raw & 0x8000 and raw != 0xFFFF:
            drift = want - (raw & 0x7FFF)
        # the count is wrong before the declaration of the checkpoint's class (a declaration always reads as
        # itself) and after the last declaration whose class is already used before that point
        up = next((x[0] for x in ev if x[2] == "DECL" and names.get(x[3]) == checkpoints[bad]), bad)
        used = {x[3] for x in ev if x[2] == "NEW" and x[0] < up}
        low = max([x[0] for x in ev if x[2] == "DECL" and x[0] < up and x[3] in used] +
                  [p for p in checkpoints if p < up and at.get(p) and at[p][2] == "NEW"] + [start])
        cand = [x[0] for x in ev if low < x[0] < up and x[2] == "NEW" and x[3] <= base]
        if not drift or drift < 0 or not cand:
            raise ArchiveError("object map does not line up at %d (%s)" % (bad, checkpoints[bad]))
        doubles = [c for c in cand if _double_like(d, c)]
        pick = doubles[-1] if doubles else cand[-1]
        skip.add(pick)
        if not doubles:
            later = {x[3] for x in ev if x[2] == "DECL" and pick < x[0] < up}
            if any(x[2] == "NEW" and x[3] in later and x[0] not in checkpoints for x in ev):
                raise ArchiveError("object map does not line up at %d (%s)" % (bad, checkpoints[bad]))
            loose.append((low, up))
    raise ArchiveError("object map does not line up")


def _check_loose(d, ev, names, loose):
    objs = [(e[0], e[4]) for e in ev if e[2] != "REF"]
    for a, b in loose:
        inside = [o for p, o in objs if a < p < b]
        if not inside:
            continue
        lo, hi = min(inside) - 8, max(inside) + 8
        for e in ev:
            if e[0] >= b and (names.get(e[3]), 0) in _SLOTS:
                q = e[0] + e[1]
                if q + 2 <= len(d) and lo <= struct.unpack_from("<H", d, q)[0] <= hi:
                    raise ArchiveError("an object reference points into a stretch whose numbering is not sure")


def events(d, start, base, checkpoints=None):
    ev, names = _checked_scan(d, start, base, checkpoints) if checkpoints else _scan(d, start, base)
    at = {e[0] for e in ev}
    refs = []
    for e in ev:
        b = e[0] + e[1]
        if (names.get(e[3]), 0) in _SLOTS and b not in at and b + 2 <= len(d):
            v = struct.unpack_from("<H", d, b)[0]
            if v:
                refs.append([b, 2, "REF", v, None])
    return sorted(ev + refs), names


def _cs_end(d, p):
    if d[p:p + 3] != b"\xff\xfe\xff":
        raise ArchiveError("a component's external object does not hold a string at %d" % p)
    return p + 4 + 2 * d[p + 3]


def ext_object_end(d, p):
    """End of a moExtObject_c (a component's file reference) whose data starts at p: its path and its name (each
    a new string handle, tag + string, or a reference to one written before), 7 bytes, 3 strings, 18 bytes, the
    configuration name, 16 bytes. Its parent's 8 to 20 bytes (a small u32, a time, ...) follow (plunger, MECH)."""
    for _ in range(2):
        if d[p + 1] & 0x80 and d[p + 2:p + 5] == b"\xff\xfe\xff":
            p = _cs_end(d, p + 2)
        else:
            p += 2
    p += 7
    for _ in range(3):
        p = _cs_end(d, p)
    return _cs_end(d, p + 18) + 16


def _extent(d, ev, obj, refpos, names=None):
    """[start, end) of object `obj`. A component's file reference (moExtObject_c) is read from its own layout;
    any other object is found by matching the bytes after it with the bytes after its first reference (both
    are followed by the rest of the same parent). That guess ran into the next objects for plunger's first mate."""
    owners = [x for x in ev if x[2] != "REF" and x[4] == obj]
    if not owners:
        raise ArchiveError("object %#x is referenced but never written" % obj)
    s = owners[0][0]
    if names is not None and names.get(owners[0][3]) == "moExtObject_c":
        return s, ext_object_end(d, s + owners[0][1])
    tail = d[refpos + 2:refpos + 10]
    if len(tail) < 8:
        raise ArchiveError("object %#x: reference at the end of the stream" % obj)
    for n in range(owners[0][1], min(len(d) - s, 1 << 16)):
        if d[s + n:s + n + 8] == tail:
            return s, s + n
    raise ArchiveError("object %#x: its end could not be found" % obj)


def rewrite(d, a, b, start, base, checkpoints=None, emitted=None):
    """d without [a, b), every later tag and reference renumbered. Returns bytes. emitted: a list that gets the
    position (in the result) of every tag and declaration written."""
    ev, names = events(d, start, base, checkpoints)
    out = bytearray()
    cls = {n: n for n in range(1, base + 1)}
    obj = dict(cls)
    state = {"c": base}

    def emit(x, y, skip):
        pos = x
        for e in ev:
            p = e[0]
            if p < x or p >= y or p < pos or (skip and a <= p < b):
                continue
            out.extend(d[pos:min(p, a)] + d[max(pos, b):p] if skip and pos < b and p > a else d[pos:p])
            pos = p + e[1]
            if e[2] in ("DECL", "NEW") and emitted is not None:
                emitted.append(start + len(out))
            if e[2] == "DECL":
                state["c"] += 1
                cls[e[3]] = state["c"]
                out.extend(d[p:p + e[1]])
                state["c"] += 1
                obj[e[4]] = state["c"]
            elif e[2] == "NEW":
                k = e[3]
                if k not in cls:
                    if names.get(k) is None:
                        raise ArchiveError("class %#x has no name to declare again" % k)
                    nm = names[k].encode("ascii")
                    state["c"] += 1
                    cls[k] = state["c"]
                    out.extend(_NEW_CLASS + struct.pack("<H", len(nm)) + nm)
                else:
                    out.extend(struct.pack("<H", 0x8000 | cls[k]))
                state["c"] += 1
                obj[e[4]] = state["c"]
            else:
                r = e[3]
                if r in obj:
                    out.extend(struct.pack("<H", obj[r]))
                else:
                    s, t = _extent(d, ev, r, p, names if EXT_LAYOUT else None)
                    emit(s, t, False)
                    pos = p + 2
        if skip and pos < b and y > a:
            out.extend(d[pos:a] + d[max(pos, b):y] if pos < a else d[max(pos, b):y])
        else:
            out.extend(d[pos:y])

    emit(start, len(d), True)
    return d[:start] + bytes(out) if start else bytes(out)


def _check_identity(d, start, base, checkpoints=None):
    if rewrite(d, len(d), len(d), start, base, checkpoints) != d:
        raise ArchiveError("the walker does not read this stream back byte for byte")


def mate_starts(ml, mates):
    """{position: class name} of each top-level mate object. mates: [(name, class, name offset)] as the
    roster and MatesList reader give them (the name CString follows the tag and a u16 field)."""
    out = {}
    for name, cls, off in mates:
        if off is None or off < 8:
            raise ArchiveError("mate %s has no record offset" % name)
        tag = off - 4
        decl = off - 2 - 6 - len(cls)
        if decl >= 0 and ml[decl:decl + 6] == _NEW_CLASS + struct.pack("<H", len(cls)) \
                and ml[decl + 6:off - 2] == cls.encode("ascii"):
            out[decl] = cls
        elif ml[tag + 1] & 0x80:
            out[tag] = cls
        else:
            raise ArchiveError("mate %s: no class tag in front of its name" % name)
    return out


PLAIN_REF_GUARD = True     # tests of the delete reading itself switch it off


def plain_refs(d, ev, names):
    """[(position, object index)] of the object indices stored as plain u16s (no tag) that events() does not
    walk: the component index after "02 00" in the reference object right after each moCompFace_c, and the u16
    right after each part or assembly file path. On older files (plunger, plunger_hook, RT1) they point at
    objects inside MatesList itself (sw-mates-32: deletes that left them in place opened with 0 mates)."""
    at = {e[0] for e in ev}
    faces = {e[0] + e[1] for e in ev if e[2] != "REF" and names.get(e[3]) == "moCompFace_c"}
    inner = {e[3] for e in ev if e[2] != "REF" and e[0] in faces}
    out = []
    for e in ev:
        if e[2] != "REF" and e[3] in inner:
            p = e[0] + e[1]
            if d[p:p + 2] == b"\x02\x00" and p + 4 <= len(d) and p + 2 not in at:
                v = struct.unpack_from("<H", d, p + 2)[0]
                if not v & 0x8000:
                    out.append((p + 2, v))
    for m in re.finditer(rb"\xff\xfe\xff", d):
        n = d[m.end()] if m.end() < len(d) else 0
        q = m.end() + 1 + 2 * n
        if n >= 8 and q + 2 <= len(d) and q not in at and q + 1 not in at and not d[q + 1] & 0x80 \
                and d[m.end() + 1:q].decode("utf-16-le", "replace").lower().endswith((".sldprt", ".sldasm")):
            out.append((q, struct.unpack_from("<H", d, q)[0]))
    return sorted(out)


def delete_mate(ml, mates, name):
    """Config-0-MatesList without the mate `name`. mates: [(name, class, name offset)] for every mate."""
    if len(ml) < 6:
        raise ArchiveError("MatesList is too short")
    base = struct.unpack_from("<I", ml, 0)[0] - 1
    count = struct.unpack_from("<H", ml, 4)[0]
    if count != len(mates):
        raise ArchiveError("MatesList lists %d mates but the roster has %d" % (count, len(mates)))
    starts = mate_starts(ml, mates)
    order = sorted(starts)
    _check_identity(ml, 6, base, starts)
    hit = [i for i, m in enumerate(mates) if m[0] == name]
    if len(hit) != 1:
        raise ArchiveError("mate %s is not in MatesList once" % name)
    a = [p for p in order if p <= mates[hit[0]][2]][-1]
    later = [p for p in order if p > a]
    b = later[0] if later else len(ml)
    # plain object indices the renumbering does not move: refuse when one points at the deleted mate's
    # objects or after them (they would point at the wrong object; SOLIDWORKS then lists no mates)
    ev, names = events(ml, 6, base, starts)
    gone = [e[4] for e in ev if a <= e[0] < b and e[2] != "REF"]
    if PLAIN_REF_GUARD and gone and any(v >= min(gone) for p, v in plain_refs(ml, ev, names) if not a <= p < b):
        raise ArchiveError("a component face or file reference after mate %s is stored as a plain number this "
                           "writer does not renumber yet" % name)
    emitted = []
    out = bytearray(rewrite(ml, a, b, 6, base, starts, emitted))
    struct.pack_into("<H", out, 4, count - 1)
    _reads_back(bytes(out), base, [m for m in mates if m[0] != name], emitted if EXT_LAYOUT else None)
    return bytes(out)


def _reads_back(ml, base, rest, emitted=None):
    """Refuses a MatesList the walker cannot read back byte for byte with every remaining mate where the
    reader finds it (sw-mates-09: SOLIDWORKS listed no mates for a delete our own walker could not re-read).
    emitted (FW_SLDASM_EXT_LAYOUT): the positions of the tags the delete wrote. Renumbering can turn plain
    data into a valid tag ("00 81" inside plunger's face data reads as class 256 once Concentric1 and its
    classes are gone); then the list is read again passing over exactly the tags not written, and every
    written tag and every mate must line up."""
    from . import mateslist
    try:
        defs = mateslist.read(ml, [m[0] for m in rest])
        rows = [(m[0], m[1], d.offset) for m, d in zip(rest, defs)]
        starts = mate_starts(ml, rows)
    except Exception as exc:
        raise ArchiveError("the list without the mate does not read back (%s)" % exc)
    try:
        _check_identity(ml, 6, base, starts)
        return
    except Exception as exc:
        first = exc
    if emitted is not None:
        mine = set(emitted)
        raw, _n = _scan(ml, 6, base)
        extra = frozenset(e[0] for e in raw if e[0] not in mine)
        ev, names = _scan(ml, 6, base, extra)
        if {e[0] for e in ev} == mine and _lined_up(ev, names, starts):
            return
    raise ArchiveError("the list without the mate does not read back (%s)" % first)


_NODES = ("moFutureVerAttachment_c", "moBCPartNode_c", "moBCAssemblyNode_c")


def _roster(bc):
    ev, names = events(bc, 0, 0)
    nodes = [e[0] for e in ev if e[2] != "REF" and names.get(e[3]) in _NODES]
    stop = nodes[0] if nodes else len(bc)
    ms = [e[0] for e in ev if e[2] != "REF" and names.get(e[3]) == "moBCMate_c" and e[0] < stop]
    if not ms:
        return ev, [], []
    later = [e[0] for e in ev if e[0] > ms[-1] and e[2] != "REF"]
    bounds = ms + [later[0] if later else len(bc)]
    rows = []
    for i, p in enumerate(ms):
        # config CString, name CString, u32 2, u32 type, class CString, label CString, u32 0, u32 id
        q, strs = p, []
        for _ in range(4):
            q = bc.find(b"\xff\xfe\xff", q, bounds[i + 1])
            if q < 0 or bc[q + 3] == 0xFF:
                raise ArchiveError("roster entry at %d is not laid out as expected" % p)
            n = bc[q + 3]
            strs.append(bc[q + 4:q + 4 + 2 * n].decode("utf-16-le"))
            q += 4 + 2 * n
        rows.append((strs[1], p, q + 8))
    return ev, ms, rows


def delete_roster(bc, name):
    """SwDocContentMgrInfo without the mate `name` in its top-level roster."""
    ev, ms, rows = _roster(bc)
    hit = [r for r in rows if r[0] == name]
    if len(hit) != 1:
        raise ArchiveError("mate %s is listed %d times in the roster" % (name, len(hit)))
    for (_, _, end), (_, nxt, _) in zip(rows, rows[1:]):
        if end != nxt:
            raise ArchiveError("roster entries are not back to back")
    _check_identity(bc, 0, 0)
    at = ms[0] - 2
    count = struct.unpack_from("<H", bc, at)[0]
    if count != len(rows):
        raise ArchiveError("roster count %d does not match %d entries" % (count, len(rows)))
    out = bytearray(rewrite(bc, hit[0][1], hit[0][2], 0, 0))
    struct.pack_into("<H", out, at, count - 1)
    return bytes(out)
