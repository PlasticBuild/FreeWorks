# SPDX-License-Identifier: LGPL-2.1-or-later
"""Native SOLIDWORKS save of drawing symbol edits made in FreeCAD (surface finish, datum tag, geometric tolerance,
balloon), measured on SOLIDWORKS's own one-edit saves (annladder050-r5, runs\\ann-witness-02: RtPlate-A08 and
RT1-A08, each edit on a fresh copy).

What SOLIDWORKS writes:
- deleted (W08 finish, W10 datum, W12 GD&T, W14 balloon): the symbol's display object and everything written
  inside it leave the Definition archive in one block, its view list count goes down by one, every later
  reference is renumbered. Nothing else changes (the walk sees the rest byte for byte, save stamps aside).
- moved (W07 finish, W11 GD&T): only the stored position (x, y doubles) changes: once in a finish symbol, twice in
  a GD&T frame. The attach point (leader end) stays.
- text changed (W15 GD&T tolerance 0.05 -> 0.08, W16 datum label A -> C, W17 finish machining allowance 0.2 -> 0.4):
  only that CString changes (moGtolItemTol_c / moGtolItemDatum_c, moSFSymbol_c's run of ten texts); a datum
  label also sits once more as the character of its moTextDataChar_c. Surface finish texts of any length match
  SOLIDWORKS (ann-witness-05 X04-X08); GD&T and datum texts are written at the same length only.
- not written here (refused by annsave): a datum tag moved (SOLIDWORKS slides its foot along the model edge: the
  attach point and its edge parameter change, W09) and a balloon moved (SOLIDWORKS recomputes its leader's cached
  direction and length, W13).
"""

import math
import struct

from ..sldasm import container
from . import caches
from .mfc import insert, renumber, reserialize
from .mfc.walker import WalkError

DEFINITION = "Contents/Definition"
KINDS = {  # display class -> (data class, plain name, layout kind)
    "moDisplaySFSymbol_c": ("moSFSymbol_c", "surface finish symbol", "surface_finish"),
    "moDisplayDatumTag_c": ("moDatumTag_c", "datum tag", "datum"),
    "moDisplayGtol_c": ("moGtolData_c", "geometric tolerance", "gtol"),
    "moDisplayBalloonNote_c": ("moBalloonNoteData_c", "balloon", "balloon"),
}
# kinds held by the r5 witness drawings (RtPlate-A08, RT1-A08) and the r7 ones (RtPlate-A12: a revision table on
# sheet 1, the edits on sheet 2), where every delete and move written here gave SOLIDWORKS's own bytes (save
# stamps aside)
VERIFIED = ("centerlines", "geometric tolerances", "datum tags", "surface finish symbols", "balloons", "BOM tables",
            "revision tables")
MOVE_COPIES = {"surface_finish": 1, "gtol": 2}   # how many times SOLIDWORKS stores the position


class SymbolRefused(Exception):
    """A symbol edit the native save does not write; the message says why in plain words."""


def _cstr(d, at):
    if d[at:at + 3] != b"\xff\xfe\xff":
        return None
    n = d[at + 3]
    return d[at + 4:at + 4 + 2 * n].decode("utf-16-le")


def symbols(data, r=None, a=None):
    """{name: (display object, data object, kind)} for every symbol of a walked Definition."""
    r = r or renumber.walk(data)
    a = a or reserialize.Archive(data, r)
    out = {}
    for o, name in a.name.items():
        if name not in KINDS:
            continue
        inner = [x for x in a.subtree(o) if a.name[x] == KINDS[name][0]]
        if len(inner) != 1:
            raise SymbolRefused("a %s has an unexpected layout" % KINDS[name][1])
        names = [x for _at, kind, x in a.children.get(inner[0], []) if kind == "new" and a.name[x] == "moNodeName_c"]
        label = _cstr(data, a.body_at[names[0]]) if names else None
        if not label:
            raise SymbolRefused("a %s has no name of its own" % KINDS[name][1])
        out[label] = (o, inner[0], KINDS[name][2])
    return out, r, a


def _list_count(data, a, r, disp):
    """Offset of the u16 count of the typed list that holds ``disp`` (the items of a list follow each other)."""
    parent = next((o for o, sites in a.children.items() for _at, kind, x in sites if kind == "new" and x == disp), None)
    if parent is None:
        return None
    sibs = [x for _at, kind, x in sorted(a.children[parent]) if kind == "new"]
    i = sibs.index(disp)
    first = i
    while first > 0 and r.ends[sibs[first - 1]] == a.tag_at[sibs[first]]:
        first -= 1
    last = i
    while last + 1 < len(sibs) and r.ends[sibs[last]] == a.tag_at[sibs[last + 1]]:
        last += 1
    at = a.tag_at[sibs[first]] - 2
    if struct.unpack_from("<H", data, at)[0] != last - first + 1:
        return None
    return at


def _own_spans(a, r, o):
    lo, spans = a.tag_at[o], []
    for _at, kind, x in sorted(a.children.get(o, [])):
        if kind == "new":
            spans.append((lo, a.tag_at[x]))
            lo = r.ends[x]
    spans.append((lo, r.ends[o]))
    return spans


def edit(raw, deletes=(), moves=None, attach=None):
    """Container bytes with the named symbols deleted and moved. moves: {name: ((old x, y), (new x, y))} in sheet
    metres (old = the position read on open); attach: {balloon name: its leader end (x, y)} for balloon moves.
    Raises SymbolRefused with the reason."""
    moves = moves or {}
    arch = container.parse(raw)
    data = arch.get(DEFINITION)
    try:
        found, r, a = symbols(data)
    except WalkError as exc:
        raise SymbolRefused("symbol edits are not saved yet for this drawing (it holds items the native save does "
                            "not read yet: %s)" % str(exc).split(" at ")[0])
    blocked = [k for k in renumber.unverified(r) if k not in VERIFIED]
    if blocked:
        raise SymbolRefused("symbol edits are not saved yet for a drawing that also has %s (not checked against "
                            "SOLIDWORKS yet)" % ", ".join(blocked))
    drop, counts, patches = set(), {}, []
    for name in deletes:
        if name not in found:
            raise SymbolRefused("symbol %s is not in the drawing" % name)
        disp, _inner, kind = found[name]
        at = _list_count(data, a, r, disp)
        if at is None:
            raise SymbolRefused("%s %s is not in a view's symbol list" % (KINDS[a.name[disp]][1], name))
        own = set(a.subtree(disp))
        lo, hi = a.tag_at[disp], r.ends[disp]
        # a balloon shares its model reference chain with later items; the writer re-emits a shared child at its
        # next use (what SOLIDWORKS does too, witness W14), and the read-back below refuses when that fails
        for ref_at, idx, how in r.refs:
            if kind != "balloon" and how in ("obj", "big") and idx in own and not lo <= ref_at < hi:
                raise SymbolRefused("%s %s is used by another item of the drawing" % (KINDS[a.name[disp]][1], name))
        drop.add(lo)
        counts[at] = counts.get(at, struct.unpack_from("<H", data, at)[0]) - 1
    for name, (old, new) in moves.items():
        if name not in found:
            raise SymbolRefused("symbol %s is not in the drawing" % name)
        disp, inner, kind = found[name]
        if name in deletes:
            continue
        if kind == "datum":
            got = _datum_move(data, a, r, disp, inner, old, new)
            if got is None:
                raise SymbolRefused("datum tag %s: its stored position and foot were not found" % name)
            patches += got
            continue
        if kind == "balloon":
            if attach is None or name not in attach:
                raise SymbolRefused("balloon %s: its leader end is not known" % name)
            got = _balloon_move(data, a, r, disp, inner, old, new, attach[name])
            if got is None:
                raise SymbolRefused("balloon %s: its stored position and leader were not found" % name)
            patches += got
            continue
        key = struct.pack("<2d", *old)
        sites = []
        for s, e in _own_spans(a, r, inner):
            p = data.find(key, s, e)
            while p >= 0 and p + 16 <= e:
                sites.append(p)
                p = data.find(key, p + 1, e)
        if len(sites) != MOVE_COPIES[kind]:
            raise SymbolRefused("%s %s: its stored position was not found" % (KINDS[a.name[disp]][1], name))
        patches += [(p, 16, struct.pack("<2d", *new)) for p in sites]
    new = a.write(drop=drop, u16_edits=counts, patches=patches)
    try:
        left, _r, _a = symbols(new)
    except (WalkError, SymbolRefused):
        raise SymbolRefused("the symbol edit did not read back")
    if set(deletes) & set(left) or len(left) != len(found) - len(set(deletes)):
        raise SymbolRefused("the symbol edit did not read back")
    return caches.added_view_payload(raw, {DEFINITION: new})


FINISH_FIELDS = ("machining allowance", "other roughness value", "production method", "sampling length",
                 "maximum roughness", "minimum roughness", "roughness spacing")


def _cstrs(data, a, r, o):
    """[(offset, length in bytes, text)] of the CStrings in an object's own bytes, in order."""
    out = []
    for s, e in _own_spans(a, r, o):
        p = s
        while p + 4 <= e:
            if data[p:p + 3] == b"\xff\xfe\xff" and data[p + 3] != 0xFF and p + 4 + 2 * data[p + 3] <= e:
                n = data[p + 3]
                try:
                    out.append((p, 4 + 2 * n, data[p + 4:p + 4 + 2 * n].decode("utf-16-le")))
                    p += 4 + 2 * n
                    continue
                except UnicodeDecodeError:
                    pass
            p += 1
    return out


def _cstr_bytes(text):
    if len(text) > 254:
        raise SymbolRefused("a symbol text longer than 254 characters is not saved")
    return b"\xff\xfe\xff" + bytes([len(text)]) + text.encode("utf-16-le")


def _text_sites(data, a, r, disp, inner, kind, field, old):
    """[(offset, old length, new-bytes maker)] where SOLIDWORKS keeps ``field`` of a symbol (old = its value)."""
    sub = [x for x in a.subtree(disp)]
    if kind == "surface_finish":
        index = int(field)
        run = _cstrs(data, a, r, inner)
        for i in range(len(run) - 9):
            if all(run[i + k][0] + run[i + k][1] == run[i + k + 1][0] for k in range(9)):
                at, ln, text = run[i + index]
                if text != old:
                    break
                return [(at, ln, _cstr_bytes)]
        return None
    if kind == "gtol":
        cls, nth = ("moGtolItemTol_c", 0) if field == "tolerance" else ("moGtolItemDatum_c", int(field))
        items = [x for x in sub if a.name[x] == cls]
        items.sort(key=lambda x: a.tag_at[x])
        if nth >= len(items):
            return None
        strs = [t for t in _cstrs(data, a, r, items[nth]) if t[2]]
        if len(strs) != 1 or strs[0][2] != old:
            return None
        return [(strs[0][0], strs[0][1], _cstr_bytes)]
    if kind == "datum":
        texts = [x for x in sub if a.name[x] == "moGenericText_c"]
        chars = [x for x in sub if a.name[x] == "moTextDataChar_c"]
        if len(texts) != 1 or len(chars) != len(old) or not old:
            return None
        first = _cstrs(data, a, r, texts[0])
        if not first or first[0][2] != old or first[0][0] != a.body_at[texts[0]]:
            return None
        chars.sort(key=lambda x: a.tag_at[x])
        out = [(first[0][0], first[0][1], _cstr_bytes)]
        for i, x in enumerate(chars):   # each character after its two indices and metrics
            at = a.body_at[x] + 36
            if data[at:at + 2] != old[i].encode("utf-16-le"):
                return None
            out.append((at, 2, lambda t, i=i: t[i].encode("utf-16-le")))
        return out
    return None


# GD&T texts of another length (annladder050-r8/r10c, runs\ann-witness-05 X01/X02 and ann-witness-08 Y01-Y05, RtPlate
# and RT1): a tolerance rewrites its text and the frame's width (one double in moGtolData_c's own bytes after the
# text); the width grows by the same amount for every digit and by half that for a point:
#   width = (44998 + 13770 x digits + 6885 x points) / 5300000 m  (all six SOLIDWORKS saves, to the last bit)
# A datum letter in the frame (Y05 A -> AB) rewrites its text only. Other characters (letters in a tolerance) are not
# measured one by one, so they stay refused. On by default (opencheck-sym050): "SlddrwGtolTextLength" (Mod/FreeWorks).
GTOL_PARAM = "SlddrwGtolTextLength"
GTOL_CHARS = "0123456789."


def gtol_lengths_on():
    try:
        from .. import params
        return params().GetBool(GTOL_PARAM, True)
    except Exception:
        return True


def gtol_width(text):
    """SOLIDWORKS's frame width (m) for a tolerance of digits and points; None for other characters."""
    if not text or any(c not in GTOL_CHARS for c in text):
        return None
    return (44998 + 13770 * sum(c.isdigit() for c in text) + 6885 * text.count(".")) / 5300000


def _gtol_width_site(data, a, r, disp, old):
    """Offset of the frame width double, the only double in the GD&T data's own bytes equal to gtol_width(old)."""
    want = gtol_width(old)
    if want is None:
        return None
    inner = [x for x in a.subtree(disp) if a.name[x] == "moGtolData_c"]
    if len(inner) != 1:
        return None
    hits = []
    for s, e in _own_spans(a, r, inner[0]):
        for p in range(s, e - 7):
            v = struct.unpack_from("<d", data, p)[0]
            if abs(v - want) <= 1e-15:
                hits.append(p)
    return hits[0] if len(hits) == 1 else None


# Datum tag labels of another length (annladder050-r8/r10c, runs\ann-witness-05 X09 A -> AB and ann-witness-08 Y07
# A -> IW, RtPlate and RT1): SOLIDWORKS rewrites the label text, adds or removes one moTextDataChar_c object per
# letter (40 bytes: its two indices, zero metrics, the letter) and sets the line's counts: the suObArray count
# (letters + 1, its first u16) and the line head's last index (letters - 1, u32 after its first 4 bytes). Every later
# object reference is renumbered (mfc insert, as for notes of another length). Checked for one and two letters.
# On by default (opencheck-sym050): Preferences "SlddrwDatumLabelLength" (Mod/FreeWorks).
DATUM_PARAM = "SlddrwDatumLabelLength"
DATUM_MAX = 2


def datum_lengths_on():
    try:
        from .. import params
        return params().GetBool(DATUM_PARAM, True)
    except Exception:
        return True


def datum_label_ok(new):
    """None when ``new`` is a datum label written natively, else the plain reason."""
    if new and new.isalpha() and new.isupper() and new.isascii():
        if len(new) == 1 or (len(new) <= DATUM_MAX and datum_lengths_on()):
            return None
    if datum_lengths_on():
        return "a datum label must be one or two capital letters"
    return "a label other than one capital letter is not saved yet"


def _datum_label_resize(data, name, old, new):
    """New Definition with datum tag ``name``'s label ``old`` rewritten as ``new`` (another number of letters)."""
    found, r, a = symbols(data)
    disp, _inner, kind = found[name]
    sub = list(a.subtree(disp))
    texts = [x for x in sub if a.name[x] == "moGenericText_c"]
    chars = sorted((x for x in sub if a.name[x] == "moTextDataChar_c"), key=lambda x: a.tag_at[x])
    arrs = [x for x in sub if a.name[x] == "suObArray"]
    heads = [x for x in sub if a.name[x] == "moTextDataLineHead_c"]
    bad = SymbolRefused("datum tag %s: its label is not stored as measured (another number of letters is not saved)"
                        % name)
    if kind != "datum" or len(texts) != 1 or len(chars) != len(old) or len(arrs) != 1 or len(heads) != 1:
        raise bad
    first = _cstrs(data, a, r, texts[0])
    if not first or first[0][2] != old or first[0][0] != a.body_at[texts[0]]:
        raise bad
    for i, x in enumerate(chars):
        b = a.body_at[x]
        if r.ends[x] - b != 38 or struct.unpack_from("<II", data, b) != (i, i) \
                or data[b + 36:b + 38] != old[i].encode("utf-16-le") \
                or (i and a.tag_at[x] != r.ends[chars[i - 1]]):
            raise bad
    at_count, at_last = a.body_at[arrs[0]], a.body_at[heads[0]] + 4
    if struct.unpack_from("<H", data, at_count)[0] != len(old) + 1 \
            or struct.unpack_from("<I", data, at_last)[0] != len(old) - 1:
        raise bad
    body = bytearray(data[a.body_at[chars[-1]]:r.ends[chars[-1]]])
    block = bytearray()
    for i, ch in enumerate(new):
        struct.pack_into("<II", body, 0, i, i)
        body[36:38] = ch.encode("utf-16-le")
        block += b"\0\0" + body
    inserts = [dict(offset=first[0][0], replace=first[0][1], block=_cstr_bytes(new), sites=[], host={}),
               dict(offset=a.tag_at[chars[0]], replace=r.ends[chars[-1]] - a.tag_at[chars[0]], block=bytes(block),
                    sites=[(40 * i, "class:moTextDataChar_c") for i in range(len(new))], host={})]
    edits = [(at_count, 2, struct.pack("<H", len(new) + 1)), (at_last, 4, struct.pack("<I", len(new) - 1))]
    try:
        out = insert.rebuild(data, r, inserts, edits)
        renumber.walk(out)
    except WalkError as exc:
        raise SymbolRefused("datum tag %s: its label of another length did not write (%s)" % (name, exc))
    return out


# A secondary datum added to or taken from a GD&T frame (annladder050-r8/r10c, runs\ann-witness-05 X03, RtPlate and
# RT1, against X00): the empty datum item (moGtolItemDatum_c: u32 0, u16 0, u32 0, u16 0) gets its flag u16 = 1 and
# the letter's CString after it, and the frame data keeps the compartment width: the double after the primary's
# (moGtolData_c own bytes) becomes the primary's value (0.007 m on both drawings, the same for one or two letters,
# Y05). Taking it away is the same pair of byte states read the other way. Only the secondary, with a primary and
# no tertiary. On by default (opencheck-sym050): "SlddrwGtolSecondaryDatum" (Mod/FreeWorks).
GTOL_DATUM_PARAM = "SlddrwGtolSecondaryDatum"


def gtol_datum_on():
    try:
        from .. import params
        return params().GetBool(GTOL_DATUM_PARAM, True)
    except Exception:
        return True


def _gtol_letters(t):
    return bool(t) and len(t) <= DATUM_MAX and t.isalpha() and t.isupper() and t.isascii()


def gtol_datum_ok(field, old, new):
    """None when a frame's datum ``field`` going from or to empty is written natively, else the plain reason."""
    if field != "1":
        return "only the secondary datum can be added or taken away"
    if not gtol_datum_on():
        return "a datum added to or taken from a frame is not saved yet"
    if not _gtol_letters(new or old):
        return "a secondary datum must be one or two capital letters"
    return None


def _own_raw(a, r, o, k):
    """Raw offset of byte k of an object's own bytes counted from its tag (as _own_spans gives them)."""
    for s, e in _own_spans(a, r, o):
        if k < e - s:
            return s + k
        k -= e - s
    return None


def _gtol_secondary(data, a, r, disp, old, new):
    """Patches adding (old empty) or taking away (new empty) a frame's secondary datum; None when not as measured."""
    sub = list(a.subtree(disp))
    items = sorted((x for x in sub if a.name[x] == "moGtolItemDatum_c"), key=lambda x: a.tag_at[x])
    inner = [x for x in sub if a.name[x] == "moGtolData_c"]
    if len(items) != 3 or len(inner) != 1:
        return None
    texts = [[t for t in _cstrs(data, a, r, x) if t[2]] for x in items]
    if len(texts[0]) != 1 or not _gtol_letters(texts[0][0][2]) or texts[2]:
        return None
    b = a.body_at[items[1]]
    if old:
        if len(texts[1]) != 1 or texts[1][0][2] != old or texts[1][0][0] != b + 6 \
                or data[b + 4:b + 6] != b"\x01\x00":
            return None
        flag = (b + 4, 2 + texts[1][0][1], b"\0\0")
    else:
        if texts[1] or data[b:b + 12] != bytes(12) or r.ends[items[1]] - b != 12:
            return None
        flag = (b + 4, 2, b"\x01\x00" + _cstr_bytes(new))
    own = b"".join(data[s:e] for s, e in _own_spans(a, r, inner[0]))
    width = None
    for k in range(len(own) - 15):   # the primary's compartment width, then the secondary's
        u, v = struct.unpack_from("<2d", own, k)
        if 0.001 < u < 0.05 and abs(u - 0.007) < 1e-12 and (v == 0.0 if not old else v == u):
            if width is not None:
                return None
            width = k + 8
    if width is None:
        return None
    at = _own_raw(a, r, inner[0], width)
    if at is None or _own_raw(a, r, inner[0], width + 7) != at + 7:
        return None
    prim = struct.unpack_from("<d", own, width - 8)[0]
    return [flag, (at, 8, struct.pack("<d", prim if new else 0.0))]


def length_ok(kind, field, old, new):
    """None when a text of another length is written, else the plain reason (also used by the PropertyManager)."""
    if len(new) == len(old) or kind == "surface_finish":
        return None
    if kind == "gtol" and field != "tolerance" and not (old and new):
        return gtol_datum_ok(field, old, new)
    if kind == "datum":
        return datum_label_ok(new)
    if kind == "gtol" and gtol_lengths_on():
        if field == "tolerance":
            if gtol_width(old) is None or gtol_width(new) is None:
                return "only digits and a point are checked against SOLIDWORKS for a tolerance of another length"
            return None
        if new and new.isalpha() and new.isupper():
            return None
        return "a datum letter in a frame must be capital letters"
    return "a text of another length (%r to %r) is not saved yet (only same-length edits are checked against " \
           "SOLIDWORKS)" % (old, new)


def edit_texts(raw, texts):
    """Container bytes with symbol texts changed. texts: {name: {field: (old, new)}}; fields: a surface finish's
    text index (0-6, FINISH_FIELDS order), a GD&T frame's "tolerance" or datum index ("0".."2"), a datum tag's
    "label". Raises SymbolRefused with the reason."""
    arch = container.parse(raw)
    data = arch.get(DEFINITION)
    try:
        found, r, a = symbols(data)
    except WalkError as exc:
        raise SymbolRefused("symbol edits are not saved yet for this drawing (it holds items the native save does "
                            "not read yet: %s)" % str(exc).split(" at ")[0])
    blocked = [k for k in renumber.unverified(r) if k not in VERIFIED]
    if blocked:
        raise SymbolRefused("symbol edits are not saved yet for a drawing that also has %s (not checked against "
                            "SOLIDWORKS yet)" % ", ".join(blocked))
    patches, resizes = [], []
    for name, fields in texts.items():
        if name not in found:
            raise SymbolRefused("symbol %s is not in the drawing" % name)
        disp, inner, kind = found[name]
        what = KINDS[a.name[disp]][1]
        for field, (old, new) in fields.items():
            if old == new:
                continue
            if kind == "datum" and datum_label_ok(new):
                raise SymbolRefused("datum tag %s: %s" % (name, datum_label_ok(new)))
            if "\n" in new or "\r" in new:
                raise SymbolRefused("%s %s: a text of more than one line is not saved yet" % (what, name))
            # surface finish texts of any length: SOLIDWORKS rewrites only the text (ann-witness-05 X04-X08); the
            # others keep a width (GD&T frame) or character records (datum tag) not written yet
            why = length_ok(kind, field, old, new)
            if why:
                raise SymbolRefused("%s %s: %s" % (what, name, why))
            if kind == "datum" and len(new) != len(old):
                resizes.append((name, old, new))   # written below (objects added or removed)
                continue
            if kind == "gtol" and field != "tolerance" and not (old and new):
                more = _gtol_secondary(data, a, r, disp, old, new)
                if not more:
                    raise SymbolRefused("%s %s: its datum items are not stored as measured (a datum added or "
                                        "taken away is not saved)" % (what, name))
                patches += more
                continue
            sites = _text_sites(data, a, r, disp, inner, kind, field, old)
            if not sites:
                raise SymbolRefused("%s %s: where its text %r is stored was not found" % (what, name, old))
            patches += [(at, ln, make(new)) for at, ln, make in sites]
            if kind == "gtol" and field == "tolerance" and len(new) != len(old):
                at = _gtol_width_site(data, a, r, disp, old)
                if at is None:
                    raise SymbolRefused("%s %s: its frame width was not found" % (what, name))
                patches.append((at, 8, struct.pack("<d", gtol_width(new))))
    if not patches and not resizes:
        return raw
    new_data = a.write(patches=patches) if patches else data
    for name, old, new in resizes:
        new_data = _datum_label_resize(new_data, name, old, new)
    try:
        left, _r, _a = symbols(new_data)
    except (WalkError, SymbolRefused):
        raise SymbolRefused("the symbol text edit did not read back")
    if set(left) != set(found):
        raise SymbolRefused("the symbol text edit did not read back")
    return caches.added_view_payload(raw, {DEFINITION: new_data})


def _raw_at(a, r, o, k):
    """Raw offset of byte k of an object's body, counted over its own bytes (without the objects written inside
    it). From the body, not the tag: an object whose tag declares its class has a longer tag (ann-witness-04: the
    sheet-2 datum tag is not the first in its drawing)."""
    k += a.body_at[o] - a.tag_at[o]
    for s, e in _own_spans(a, r, o):
        if k < e - s:
            return s + k
        k -= e - s
    return None


def _dbl(data, at, n=1):
    return struct.unpack_from("<%dd" % n, data, at)


def _near(u, v, tol=1e-9):
    return all(abs(x - y) <= tol for x, y in zip(u, v))


# datum tag (moDatumTag_c own body bytes, ann-witness-02 W09): model edge start/end @191/@215 (x, y, z), model
# point on the edge's line @287, sheet attach @467, sheet edge start/end @497/@521, box offset from the attach
# across the edge @547, box @688 (x, y, z); its moParametricPoint_c: model point @0, sheet attach @24, edge
# parameter @103
DATUM_AT = {"m0": 191, "m1": 215, "model": 287, "attach": 467, "s0": 497, "s1": 521, "offset": 547, "box": 688}
PPOINT_AT = {"model": 0, "attach": 24, "param": 103}
APOINT_AT = {"attach": 0, "model": 24, "param": 50}     # the same foot once more in its moAttachPointData_c


def _datum_move(data, a, r, disp, inner, old, new):
    """Patches for a datum tag moved by SOLIDWORKS's rule: the box goes where it was put, its foot slides along
    its edge to the point straight across from the box (W09: RtPlate on a horizontal edge, RT1 on a vertical one)."""
    pps = [x for x in a.subtree(disp) if a.name[x] == "moParametricPoint_c"]
    aps = [x for x in a.subtree(disp) if a.name[x] == "moAttachPointData_c"]
    if len(pps) != 1 or len(aps) != 1 or r.ends[inner] - a.body_at[inner] < 722:
        return None
    at = {k: _raw_at(a, r, inner, v) for k, v in DATUM_AT.items()}
    pat = {k: _raw_at(a, r, pps[0], v) for k, v in PPOINT_AT.items()}
    aat = {k: _raw_at(a, r, aps[0], v) for k, v in APOINT_AT.items()}
    if None in at.values() or None in pat.values() or None in aat.values():
        return None
    box = _dbl(data, at["box"], 3)
    if box[:2] != tuple(old):
        return None
    m0, m1 = _dbl(data, at["m0"], 3), _dbl(data, at["m1"], 3)
    s0, s1 = _dbl(data, at["s0"], 3), _dbl(data, at["s1"], 3)
    attach, model = _dbl(data, at["attach"], 3), _dbl(data, at["model"], 3)
    t_old = _dbl(data, pat["param"])[0]
    ex, ey = s1[0] - s0[0], s1[1] - s0[1]
    length2 = ex * ex + ey * ey
    if length2 < 1e-12:
        return None
    # the stored foot must be the edge-line point of the stored parameter, else the layout is not understood
    if not (_near(attach[:2], (s0[0] + t_old * ex, s0[1] + t_old * ey), 1e-8)
            and _near(model, [m0[i] + t_old * (m1[i] - m0[i]) for i in range(3)], 1e-8)
            and _near(_dbl(data, pat["model"], 3), model, 1e-12) and _near(_dbl(data, pat["attach"], 3), attach, 1e-12)
            and _near(_dbl(data, aat["model"], 3), model, 1e-12) and _near(_dbl(data, aat["attach"], 3), attach, 1e-12)
            and _near(_dbl(data, aat["param"]), (t_old,), 1e-12)):
        return None
    if abs(ex) > 1e-9 and abs(ey) > 1e-9:
        raise SymbolRefused("moving datum tag on a slanted edge is not saved yet (only edges along the sheet's x or y "
                            "are checked against SOLIDWORKS)")
    horizontal = abs(ey) <= 1e-9
    offset_old = _dbl(data, at["offset"])[0]
    if not _near((offset_old,), ((box[1] - attach[1]) if horizontal else (box[0] - attach[0]),), 1e-8):
        return None
    t = ((new[0] - s0[0]) * ex + (new[1] - s0[1]) * ey) / length2
    foot = (s0[0] + t * ex, s0[1] + t * ey, attach[2])
    point = tuple(m0[i] + t * (m1[i] - m0[i]) for i in range(3))
    offset = (new[1] - foot[1]) if horizontal else (new[0] - foot[0])
    pack = lambda *v: struct.pack("<%dd" % len(v), *v)
    return [(at["model"], 24, pack(*point)), (at["attach"], 24, pack(*foot)), (at["offset"], 8, pack(offset)),
            (at["box"], 16, pack(*new)), (pat["model"], 24, pack(*point)), (pat["attach"], 24, pack(*foot)),
            (pat["param"], 8, pack(t)), (aat["attach"], 24, pack(*foot)), (aat["model"], 24, pack(*point)),
            (aat["param"], 8, pack(t))]


def _balloon_move(data, a, r, disp, inner, old, new, attach):
    """Patches for a balloon moved: its centre (moGenericText_c, once) and its leader's cached direction (unit
    vector from the leader end to the centre) and length in moBalloonNoteData_c (W13, RtPlate and RT1)."""
    import math
    texts = [x for x in a.subtree(disp) if a.name[x] == "moGenericText_c"]
    sites = []
    key = struct.pack("<2d", *old)
    for x in texts:
        for s, e in _own_spans(a, r, x):
            p = data.find(key, s, e)
            while p >= 0 and p + 16 <= e:
                sites.append(p)
                p = data.find(key, p + 1, e)
    if len(sites) != 1:
        return None
    def leader(c):
        dx, dy = c[0] - attach[0], c[1] - attach[1]
        n = math.hypot(dx, dy)
        return (dx / n, dy / n, n) if n > 1e-12 else None
    was, now = leader(old), leader(new)
    if was is None or now is None:
        return None
    found = []
    for s, e in _own_spans(a, r, inner):
        for p in range(s, e - 31):
            u = _dbl(data, p, 2)
            if _near(u, was[:2], 1e-9) and _near(_dbl(data, p + 24), was[2:], 1e-12):
                found.append(p)
    if len(found) != 1:
        return None
    p = found[0]
    return [(sites[0], 16, struct.pack("<2d", *new)), (p, 16, struct.pack("<2d", *now[:2])),
            (p + 24, 8, struct.pack("<d", now[2]))]


# ---------------------------------------------------------------- symbols carried with their view (CARRY)
# SOLIDWORKS moves a view's symbols with the view (ann-witness-09, annladder050-r11 -Carry: Drawing View1 of RtPlate-A08
# and RT1-A08 moved +12/-7, -20/+15 and +15/0 mm): it adds the view's move to every sheet point of the view's finish
# symbols, datum tags and geometric tolerances, the symbol's own position included, and to nothing else (model points,
# z values, the datum box offset across its edge and the edge parameter keep their bytes). A balloon's points are sheet
# points too (drwballoon-w04 W98, RT1: Drawing View3 moved +12/-7 mm): its attach point and its two copies and its
# centre move with the view, z and everything else keep their bytes (_balloon_points). Own-body offsets of the (x, y) pairs it moves, and the own sizes
# of the objects these offsets were read on (another size is not checked against SOLIDWORKS):
CARRY_AT = {
    "moSFSymbol_c": (606, 642, 702, 726),          # attach, position, attach copy, the attach edge's far point
    "moDatumTag_c": (467, 497, 521, 688),          # attach (foot), sheet edge start and end, box
    "moGtolData_c": (578, 612, 706, 730, 798),     # attach, position, attach copy, leader end, position copy
    "moAttachPointData_c": (0,),                   # attach
    "moParametricPoint_c": (24, 54, 78),           # attach, leader points (all zero when unused)
}
CARRY_SIZES = {"moSFSymbol_c": 779, "moDatumTag_c": 716, "moGtolData_c": 826, "moAttachPointData_c": 395,
               "moParametricPoint_c": 119}
# pairs that hold the same point (checked before any byte is written, so a layout not understood is refused)
CARRY_SAME = {"surface_finish": (("moSFSymbol_c", 606), ("moSFSymbol_c", 702), ("moAttachPointData_c", 0),
                                 ("moParametricPoint_c", 24)),
              "datum": (("moDatumTag_c", 467), ("moAttachPointData_c", 0), ("moParametricPoint_c", 24)),
              "gtol": (("moGtolData_c", 578), ("moGtolData_c", 706), ("moAttachPointData_c", 0),
                       ("moParametricPoint_c", 24), ("moParametricPoint_c", 54))}
CARRY_COPIES = {"gtol": (("moGtolData_c", 612), ("moGtolData_c", 798)), "datum": (),
                "surface_finish": ()}
# On by default (opencheck-carry050-r2: our saves open in SOLIDWORKS with the symbols where SOLIDWORKS puts them); a user
# can still turn SlddrwCarrySymbols off, and then a view moved with symbols is refused as before
CARRY = False
CARRY_PARAM = "SlddrwCarrySymbols"


def carry_on():
    """CARRY, or the user parameter SlddrwCarrySymbols (default on)."""
    if CARRY:
        return True
    try:
        from .. import params
        return params().GetBool(CARRY_PARAM, True)
    except Exception:
        return True


def carry_spans(data):
    """[(start, end)] of every symbol's bytes in a Definition (the view writer leaves them to carry); [] when the
    symbols cannot be read."""
    try:
        found, r, a = symbols(data)
    except Exception:
        return []
    return [(a.tag_at[disp], r.ends[disp]) for disp, _inner, _kind in found.values()]


def carry_patches(data, found, r, a, name, dx, dy):
    """Patches that move symbol ``name``'s sheet points by (dx, dy) metres, as SOLIDWORKS does with its view."""
    disp, inner, kind = found[name]
    what = KINDS[a.name[disp]][1]
    if kind == "balloon":
        pts = _balloon_points(data, a, r, disp, name)
        patches = []
        for p in pts["attach"] + [pts["centre"]]:
            v = _dbl(data, p, 2)
            patches.append((p, 16, struct.pack("<2d", v[0] + dx, v[1] + dy)))
        return patches
    objs = {}
    for x in a.subtree(disp):
        cls = a.name[x]
        if cls in CARRY_AT:
            if cls in objs:
                raise SymbolRefused("%s %s has a layout not checked against SOLIDWORKS yet (moving it with its view "
                                    "is not saved)" % (what, name))
            objs[cls] = x
    need = {cls for cls, _k in CARRY_SAME[kind]} | {cls for cls, _k in CARRY_COPIES[kind]}
    for cls, x in objs.items():
        size = sum(e - s for s, e in _own_spans(a, r, x)) - (a.body_at[x] - a.tag_at[x])
        if size != CARRY_SIZES[cls]:
            raise SymbolRefused("%s %s has a layout not checked against SOLIDWORKS yet (moving it with its view is "
                                "not saved)" % (what, name))
    if not need <= set(objs):
        raise SymbolRefused("%s %s: its stored points were not found" % (what, name))

    def at(cls, k):
        p = _raw_at(a, r, objs[cls], k)
        if p is None or _raw_at(a, r, objs[cls], k + 23) != p + 23:
            raise SymbolRefused("%s %s: its stored points were not found" % (what, name))
        return p
    for group in (CARRY_SAME[kind], CARRY_COPIES[kind]):
        vals = [_dbl(data, at(cls, k), 3) for cls, k in group]
        if any(v != vals[0] for v in vals[1:]):
            raise SymbolRefused("%s %s: its stored points do not match (moving it with its view is not saved)"
                                % (what, name))
    patches = []
    for cls, x in objs.items():
        for k in CARRY_AT[cls]:
            p = at(cls, k)
            v = _dbl(data, p, 3)
            if v == (0.0, 0.0, 0.0):
                continue   # an unused leader point
            if not all(map(math.isfinite, v)) or not (-3.0 < v[0] < 3.0 and -3.0 < v[1] < 3.0):
                raise SymbolRefused("%s %s: its stored points were not read" % (what, name))
            patches.append((p, 16, struct.pack("<2d", v[0] + dx, v[1] + dy)))
    return patches


def _balloon_points(data, a, r, disp, name):
    """Where balloon ``name`` keeps its sheet points (drwballoon-w04, the same layout on all 411 balloons of the
    w01-w04 witnesses): {"attach": [moParametricPoint_c +24, moAttachPointData_c +0, the last 24 own bytes of its second
    moGenericText_c] (x, y, z each, the same point), "centre": the first moGenericText_c's (x, y, z) right after its
    text}. Raises SymbolRefused when the layout is not that one."""
    bad = SymbolRefused("balloon %s has a layout not checked against SOLIDWORKS yet (moving or rescaling its view is "
                        "not saved)" % name)
    objs = [(a.name[x], x) for x in a.subtree(disp)]
    pp = [x for c, x in objs if c == "moParametricPoint_c"]
    ap = [x for c, x in objs if c == "moAttachPointData_c"]
    gt = [x for c, x in objs if c == "moGenericText_c"]
    if len(pp) != 1 or len(ap) != 1 or len(gt) != 2:
        raise bad

    def own_size(x):
        return sum(e - s for s, e in _own_spans(a, r, x)) - (a.body_at[x] - a.tag_at[x])

    def at(x, k):
        p = _raw_at(a, r, x, k)
        if p is None or _raw_at(a, r, x, k + 23) != p + 23:
            raise bad
        return p
    head = at(gt[0], 0)
    if data[head:head + 3] != b"\xff\xfe\xff" or data[head + 3] == 0xFF:
        raise bad
    centre = at(gt[0], 4 + 2 * data[head + 3])
    attach = [at(pp[0], 24), at(ap[0], 0), at(gt[1], own_size(gt[1]) - 24)]
    vals = [_dbl(data, p, 3) for p in attach]
    c = _dbl(data, centre, 3)
    if any(v != vals[0] for v in vals[1:]) or c[2] != vals[0][2] or not all(map(math.isfinite, vals[0] + c)) \
            or not all(-3.0 < u < 3.0 for u in vals[0][:2] + c[:2]):
        raise bad
    return {"attach": attach, "centre": centre}


def carry(raw, carries):
    """Container bytes with symbols carried along with their moved view, as SOLIDWORKS does. carries: {name: (dx,
    dy)} in sheet metres. A symbol that stays where it was on the page is then a symbol move (edit) from its carried
    place. Raises SymbolRefused with the reason."""
    if not carries:
        return raw
    arch = container.parse(raw)
    data = arch.get(DEFINITION)
    try:
        found, r, a = symbols(data)
    except WalkError as exc:
        raise SymbolRefused("symbols moved with their view are not saved yet for this drawing (it holds items the "
                            "native save does not read yet: %s)" % str(exc).split(" at ")[0])
    blocked = [k for k in renumber.unverified(r) if k not in VERIFIED]
    if blocked:
        raise SymbolRefused("symbols moved with their view are not saved yet for a drawing that also has %s"
                            % ", ".join(blocked))
    patches = []
    for name, (dx, dy) in carries.items():
        if name not in found:
            raise SymbolRefused("symbol %s is not in the drawing" % name)
        patches += carry_patches(data, found, r, a, name, dx, dy)
    if not patches:
        return raw
    new = a.write(patches=patches)
    try:
        left, _r, _a = symbols(new)
    except (WalkError, SymbolRefused):
        raise SymbolRefused("the symbols moved with their view did not read back")
    if set(left) != set(found):
        raise SymbolRefused("the symbols moved with their view did not read back")
    return caches.added_view_payload(raw, {DEFINITION: new})


# Balloon text (drwballoon-w02, runs\drwballoon-w02-run on ann-witness-11 Z10, RtPlate and RT1). A balloon's upper text
# is stored twice: the shown text (first moGenericText_c CString, its line head and its character records: u16 char
# at +38, glyph width f32 at +14, the line's width f32 at line head +14) and the item number it was made from
# (second moGenericText_c and its characters, kept). A balloon given custom text (W55 item "1" -> W58 custom "7",
# same balloon, same bytes apart from save noise) also clears two "text is the item number" flags: the last character
# record's byte +178 and the first moFavoriteHandle_c's byte +74 (1 -> 0). Digits share one glyph width in the
# drawing font (W55/W58: "1", "3", "7" all 0x3b297bbf); other characters (W57 "W" 0x3b92dd46) are not measured one
# by one, so only one digit replacing one character is written. On by default (opencheck-balloon050: our saves open
# in SOLIDWORKS with the new text, still BOM balloons): "SlddrwBalloonText" (Mod/FreeWorks).
BALLOON_PARAM = "SlddrwBalloonText"
BALLOON_DIGIT_WIDTH = bytes.fromhex("bf7b293b")
BALLOON = False


def balloon_text_on():
    """BALLOON, or the user parameter SlddrwBalloonText (default on)."""
    if BALLOON:
        return True
    try:
        from .. import params
        return params().GetBool(BALLOON_PARAM, True)
    except Exception:
        return True


def balloon_text_ok(old, new):
    """None when a balloon's text ``old`` can be saved as ``new``, else the reason in plain words."""
    if len(new) != 1 or not new.isdigit() or not new.isascii():
        return "only one digit (0-9) is saved as a balloon's text yet"
    if len(old or "") != 1:
        return "a balloon whose text has more than one character is not saved yet"
    return None


def _parts(r, s, e):
    ob = sorted((at, nm) for nm, at in r.objects.values() if s <= at < e)
    return [(nm, at, (ob[i + 1][0] if i + 1 < len(ob) else e) - at) for i, (at, nm) in enumerate(ob)]


def balloon_texts(raw, texts):
    """Container bytes with balloon texts changed. texts: {balloon name: (old, new)}. Raises SymbolRefused."""
    arch = container.parse(raw)
    data = arch.get(DEFINITION)
    try:
        found, r, a = symbols(data)
    except WalkError as exc:
        raise SymbolRefused("balloon texts are not saved yet for this drawing (it holds items the native save does "
                            "not read yet: %s)" % str(exc).split(" at ")[0])
    blocked = [k for k in renumber.unverified(r) if k not in VERIFIED]
    if blocked:
        raise SymbolRefused("balloon texts are not saved yet for a drawing that also has %s (not checked against "
                            "SOLIDWORKS yet)" % ", ".join(blocked))
    out = bytearray(data)
    for name, (old, new) in texts.items():
        if old == new:
            continue
        if name not in found or found[name][2] != "balloon":
            raise SymbolRefused("balloon %s is not in the drawing" % name)
        why = balloon_text_ok(old, new)
        if why:
            raise SymbolRefused("balloon %s: %s" % (name, why))
        disp = found[name][0]
        parts = _parts(r, a.tag_at[disp], r.ends[disp])
        gen = [p for p in parts if p[0] == "moGenericText_c"]
        head = [p for p in parts if p[0] == "moTextDataLineHead_c"]
        chars = [p for p in parts if p[0] == "moTextDataChar_c"]
        fav = [p for p in parts if p[0] == "moFavoriteHandle_c"]
        if len(gen) != 2 or len(head) != 2 or len(chars) != 2 or len(fav) != 2 or chars[-1][2] <= 178 \
                or fav[0][2] <= 74:
            raise SymbolRefused("balloon %s: its text is not stored as measured" % name)
        g, h, c = gen[0][1], head[0][1], chars[0][1]
        was = old.encode("utf-16-le")
        if data[g + 2:g + 5] != b"\xff\xfe\xff" or data[g + 5] != 1 or data[g + 6:g + 8] != was \
                or data[c + 38:c + 40] != was or data[h + 14:h + 18] != data[c + 14:c + 18]:
            raise SymbolRefused("balloon %s: its text %r was not found where it is stored" % (name, old))
        if out[chars[-1][1] + 178] not in (0, 1) or out[fav[0][1] + 74] not in (0, 1):
            raise SymbolRefused("balloon %s: its text style is not stored as measured" % name)
        now = new.encode("utf-16-le")
        out[g + 6:g + 8] = now
        out[c + 38:c + 40] = now
        out[c + 14:c + 18] = BALLOON_DIGIT_WIDTH
        out[h + 14:h + 18] = BALLOON_DIGIT_WIDTH
        out[chars[-1][1] + 178] = 0          # custom text, not the item number (W58)
        out[fav[0][1] + 74] = 0
    new_data = bytes(out)
    if new_data == data:
        return raw
    try:
        symbols(new_data)
    except (WalkError, SymbolRefused):
        raise SymbolRefused("the balloon texts did not read back")
    return caches.added_view_payload(raw, {DEFINITION: new_data})
