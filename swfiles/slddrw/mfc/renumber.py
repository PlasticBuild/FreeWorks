# SPDX-License-Identifier: LGPL-2.1-or-later
"""Renumber MFC object references in a walked Definition stream."""
import contextlib
import copy
import os
import struct
from . import walker, grammar

_ONCE = None   # drawingopen r1: {(stream bytes, start): Reader or WalkError} while a drawing opens


@contextlib.contextmanager
def walk_once():
    """drawingopen r1 (post-release): while a drawing opens, the same Definition stream is walked once and the
    walk is shared (it was walked about 12 times: once per view for hide and turn, and for notes, dimensions,
    styles, center lines, symbols). Only the open's readers run inside; they only read the walk. Edits and saves
    walk afresh. Off: Mod/FreeWorks/SolidWorksFiles DrawingWalkOnce = false, or env FW_DRW_WALK_ONCE=0."""
    global _ONCE
    if _ONCE is not None or not _walk_once_on():
        yield
        return
    _ONCE = {}
    try:
        yield
    finally:
        _ONCE = None


def _walk_once_on():
    env = os.environ.get("FW_DRW_WALK_ONCE")
    if env is not None:
        return env != "0"
    try:
        import FreeCAD as App
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks/SolidWorksFiles").GetBool(
            "DrawingWalkOnce", True)
    except Exception:
        return True


def walk(data, start=36, bo_ends=None):
    """Walk a Definition stream. A broken-out section's embedded part model needs its end (bo_ends: model
    start -> end); without it the walk finds it (walk_brokenout)."""
    if _ONCE is None or bo_ends is not None or type(data) is not bytes:
        return _walk(data, start, bo_ends)
    key = (data, start)
    hit = _ONCE.get(key)
    if hit is None:
        if len(_ONCE) >= 8:
            _ONCE.clear()
        try:
            hit = _walk(data, start, None)
        except walker.WalkError as exc:
            hit = exc
        _ONCE[key] = hit
    if isinstance(hit, walker.WalkError):
        raise type(hit)(*hit.args)
    return copy.copy(hit)   # drawpcache r1 (review N2): a caller that rebinds a field (altdel: r.trace = ...) keeps it


def _walk(data, start=36, bo_ends=None):
    from . import grammar_more
    r = walker.Reader(data, grammar.G); r.p = start
    r.bo_ends = dict(bo_ends or {})
    try:
        r.ptr()
    except grammar_more.NeedEnd as e:
        if bo_ends is not None:
            raise
        return walk_brokenout(data, start, e.args[1], r.bo_ends)
    if r.p != len(data):
        raise walker.WalkError("stream not fully walked (%d of %d)" % (r.p, len(data)))
    return r


NODE_NAME = b"moNodeName_c"


def walk_brokenout(data, start, at, known):
    """Find where the embedded part model at `at` ends: just before its view's name (a moNodeName_c object),
    the first place from which the rest of the stream walks. Names the drawing wrote before the model (its
    view list) are tried first."""
    import re
    from . import grammar_more
    probe = walker.Reader(data, grammar.G); probe.p = start; probe.bo_ends = {}
    try:
        probe.ptr()
    except grammar_more.NeedEnd:
        pass
    ci = [k for k, v in probe.classes.items() if v == "moNodeName_c"]
    if not ci:
        raise walker.WalkError("broken-out part model at %d before any name" % at)
    tag = struct.pack("<H", 0x8000 | ci[0]) + b"\xff\xfe\xff"
    cands = [m.start() for m in re.finditer(re.escape(tag), data[at:])]
    cands = [at + c for c in cands]
    def name(q):
        n = data[q + 5]
        return data[q + 6:q + 6 + 2 * n]
    seen = data[:at]
    cands.sort(key=lambda q: (seen.find(b"\xff\xfe\xff" + data[q + 5:q + 6] + name(q)) < 0, q))
    last = None
    for q in cands:
        ends = dict(known); ends[at] = q
        try:
            return walk(data, start, ends)
        except grammar_more.NeedEnd as e:             # a second broken-out further on
            try:
                return walk_brokenout(data, start, e.args[1], ends)
            except walker.WalkError as e2:
                last = e2
        except walker.WalkError as e:
            last = e
    raise walker.WalkError("broken-out part model at %d: no end found (%s)" % (at, last))

def index_at(r, offset):
    """The map index that a class or object inserted at stream offset would get."""
    for at, count in r.marks:
        if at >= offset:
            return count
    return r.count

SELF_INDEX = {"moSketchBlockMgr_c": 189}     # fields holding the object's own map index (offset from its tag
                                             # when the tag declares the class)


INDEX_NOTE = "index_u32"   # r.notes key of a u32 field holding another object's map index (grammar_more)


# Classes the walk reads but no SOLIDWORKS witness has checked under a structural edit yet (hidden indices
# in their bodies would go stale). Edits that renumber refuse on drawings that hold them.
UNVERIFIED = {"sgExtEnt_c": "centerlines", "moCenterLineBetweenLines_c": "centerlines",
              "moGtolData_c": "geometric tolerances", "moDatumTag_c": "datum tags",
              "moSFSymbol_c": "surface finish symbols", "moBalloonNoteData_c": "balloons",
              "moDisplayBomTable_c": "BOM tables", "moDisplayRevisionTable_c": "revision tables"}


def unverified(r):
    """Plain names of the unverified kinds a walked drawing holds (sorted, no repeats)."""
    return sorted({UNVERIFIED[n] for _a, n, _o in r.trace if n in UNVERIFIED})


def index_fields(r):
    """Offsets of the u32 fields that hold an object's map index as a plain number (a view label's folder)."""
    return sorted({off for key, off, _owner in r.notes if key == INDEX_NOTE})


def self_index_at(data, at, name):
    """Offset of the own-index field of the object `name` tagged at `at`. The field sits at a fixed place
    in the body; SELF_INDEX counts from a declaring tag (6 bytes plus the class name). A drawing with a
    section view declares moSketchBlockMgr_c first inside the view's assembly, so the drawing's own
    manager has a 2-byte tag and the field sits that much earlier."""
    if data[at:at + 2] == b"\xff\xff":
        return at + SELF_INDEX[name]
    return at + 2 + SELF_INDEX[name] - 6 - len(name)

def renumber(data, r, first, delta):
    """Shift every reference to an index >= first by delta. Returns new bytes."""
    out = bytearray(data)
    for at, name, oi in r.trace:
        if name in SELF_INDEX and oi >= first:
            p = self_index_at(data, at, name)
            assert struct.unpack_from("<H", out, p)[0] == oi, (name, oi)
            struct.pack_into("<H", out, p, oi + delta)
    for p in index_fields(r):
        v = struct.unpack_from("<I", out, p)[0]
        if v >= first:
            struct.pack_into("<I", out, p, v + delta)
    for at, idx, kind in r.refs:
        if idx < first:
            continue
        if kind == "cls":
            v = struct.unpack_from("<H", out, at)[0]
            assert v & 0x8000 and (v & 0x7fff) == idx
            if idx + delta >= 0x7fff: raise ValueError("class index overflow")
            struct.pack_into("<H", out, at, 0x8000 | (idx + delta))
        elif kind == "obj":
            if idx + delta >= 0x7fff: raise ValueError("object index needs a big reference")
            struct.pack_into("<H", out, at, idx + delta)
        elif kind == "big":
            struct.pack_into("<I", out, at + 2, idx + delta)
    return bytes(out)

def walk_header2(data):
    """Walk the Header2 stream (moHeader_c archive without the Definition prefix)."""
    r = walker.Reader(data, grammar.G); r.header2 = True; r.p = 0
    r.ptr()
    if r.p != len(data):
        raise walker.WalkError("Header2 not fully walked (%d of %d)" % (r.p, len(data)))
    return r
