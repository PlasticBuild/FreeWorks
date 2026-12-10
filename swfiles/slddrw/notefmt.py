# SPDX-License-Identifier: LGPL-2.1-or-later
"""Note colour and note leader removal written into a native drawing (.slddrw) without SOLIDWORKS.

Measured on drw-noteleader-02 (SOLIDWORKS 2024, one edit per save, against the N00 resave of the same open), on two
drawings (RtPlate-A10-moved and the RT1 assembly drawing RT1-A10-moved), with the same bytes on both:
  - N04, a sheet note made red: in the note's moNoteData_c, the last moTextDataChar_c record of its glyph array
    carries the note's own format after the glyphs. Its byte at body + 192 goes 0 -> 1 ("own colour") and the
    COLORREF at body + 195 (u32, 0x00BBGGRR; 0xFFFFFFFF = the document's note colour) goes FFFFFFFF -> 000000FF.
    The bytes around it are fixed (body + 188: 00 00 ff ff, body + 193: 00 03) and are checked before writing.
  - N01, a view note's leader turned off: the byte at body + 395 of the note's moAttachPointData_c goes 0 -> 1. A
    note that never had a leader has 1 there. The leader's points stay in the file, as SOLIDWORKS leaves them.
Every other difference between those saves is SOLIDWORKS's per-save noise (model edge ids, unit stamps, the save
counter). Note height and bold (N02, N03) add 100 bytes of format records and are not written here.

ON since drw-notefmt-open-01 (12-09): SOLIDWORKS opened all 8 FreeWorks copies (RtPlate and RT1) with no more
errors or warnings than its own resave, each note with the colour and leader written, the same as its own N04 / N01."""
import struct

from ..sldasm import container
from . import caches
from .mfc import renumber, reserialize

ENABLED = True
DEFINITION = "Contents/Definition"
COLOUR_FLAG_AT, COLOUR_AT = 192, 195        # in the last moTextDataChar_c of the note's glyph array
GUARD_AT = ((188, b"\x00\x00\xff\xff"), (193, b"\x00\x03"))
LEADER_OFF_AT = 395                          # in the note's moAttachPointData_c
DEFAULT_COLOUR = 0xFFFFFFFF


class NoteFormatRefused(Exception):
    pass


def _parents(a):
    return {x: p for p, sites in a.children.items() for _at, kind, x in sites if kind == "new"}


def _cstr(text):
    return b"\xff\xfe\xff" + bytes([len(text)]) + text.encode("utf-16-le")


def _note(data, a, r, text):
    """The moNoteData_c of the one note whose text is ``text`` (refused when none or several)."""
    if not text or len(text) > 254:
        raise NoteFormatRefused("note %r: only a note of 1 to 254 characters is written yet" % (text or "")[:20])
    want = _cstr(text)
    par = _parents(a)
    hits = []
    for o, name in a.name.items():
        if name != "moGenericText_c":
            continue
        at = data.find(want, a.body_at[o], r.ends[o])
        if at < 0 or data[at:at + len(want)] != want:
            continue
        p = par.get(o)
        if p is not None and a.name[p] == "moNoteData_c":
            hits.append(p)
    hits = sorted(set(hits))
    if len(hits) != 1:
        raise NoteFormatRefused("note %r: %s in the drawing" % (text[:20], "not found" if not hits else
                                                                 "%d notes have this text" % len(hits)))
    return hits[0]


def _format_record(data, a, note):
    sub = a.subtree(note)
    recs = [o for o in sub if a.name[o] == "moTextDataChar_c"]
    if not recs:
        raise NoteFormatRefused("the note has no glyph records")
    last = max(recs, key=lambda o: a.body_at[o])
    b = a.body_at[last]
    for off, want in GUARD_AT:
        if data[b + off:b + off + len(want)] != want:
            raise NoteFormatRefused("the note's format record is not the measured layout")
    flag = data[b + COLOUR_FLAG_AT]
    colour = struct.unpack_from("<I", data, b + COLOUR_AT)[0]
    if flag not in (0, 1) or (flag == 0 and colour != DEFAULT_COLOUR):
        raise NoteFormatRefused("the note's colour field is not the measured layout")
    return b


def _attach(data, a, note):
    kids = [x for _at, kind, x in a.children.get(note, []) if kind == "new" and a.name[x] == "moAttachPointData_c"]
    if len(kids) != 1:
        raise NoteFormatRefused("the note has %d attach records" % len(kids))
    b = a.body_at[kids[0]]
    if data[b + LEADER_OFF_AT] not in (0, 1):
        raise NoteFormatRefused("the note's leader field is not the measured layout")
    return b


def colorref(rgb):
    """FreeCAD (r, g, b) in 0..1 -> COLORREF."""
    r, g, b = (max(0, min(255, int(round(float(c) * 255)))) for c in rgb[:3])
    return r | (g << 8) | (b << 16)


def leaders_off(raw):
    """Texts of the notes whose leader is turned off in the .slddrw ``raw`` (the byte this module writes for a deleted
    leader; SOLIDWORKS keeps the leader's points, so the reader would otherwise draw it). Read on open."""
    data = container.parse(raw).get(DEFINITION)
    if data is None:
        return set()
    r = renumber.walk(data)
    a = reserialize.Archive(data, r)
    par = _parents(a)
    out = set()
    for o, name in a.name.items():
        p = par.get(o)
        if name != "moGenericText_c" or p is None or a.name[p] != "moNoteData_c":
            continue
        at = data.find(b"\xff\xfe\xff", a.body_at[o], r.ends[o])
        if at < 0:
            continue
        text = data[at + 4:at + 4 + 2 * data[at + 3]].decode("utf-16-le", "replace")
        try:
            b = _attach(data, a, p)
        except NoteFormatRefused:
            continue
        if data[b + LEADER_OFF_AT] == 1:
            out.add(text)
    return out


def edit_definition(data, edits):
    """Definition bytes with edits = {note text: {"colour": (r, g, b) or None, "leader_off": bool}} written."""
    r = renumber.walk(data)
    a = reserialize.Archive(data, r)
    out = bytearray(data)
    for text, e in sorted(edits.items()):
        note = _note(data, a, r, text)
        if e.get("colour") is not None:
            b = _format_record(data, a, note)
            ref = colorref(e["colour"])
            if out[b + COLOUR_FLAG_AT] == 0 and ref == 0:
                raise NoteFormatRefused("note %r: black is the document's note colour; set it in SOLIDWORKS"
                                        % text[:20])
            out[b + COLOUR_FLAG_AT] = 1
            struct.pack_into("<I", out, b + COLOUR_AT, ref)
        if e.get("leader_off"):
            b = _attach(data, a, note)
            if out[b + LEADER_OFF_AT] == 1:
                raise NoteFormatRefused("note %r has no leader in the file" % text[:20])
            out[b + LEADER_OFF_AT] = 1
    return bytes(out)


def apply(raw, edits):
    """Container bytes of the .slddrw ``raw`` with the note edits written (NoteFormatRefused with the reason)."""
    if not edits:
        return raw
    arch = container.parse(raw)
    d = arch.get(DEFINITION)
    if d is None:
        raise NoteFormatRefused("the drawing has no Definition stream")
    return caches.added_view_payload(raw, {DEFINITION: edit_definition(d, edits)})
