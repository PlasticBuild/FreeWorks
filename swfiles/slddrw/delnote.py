# SPDX-License-Identifier: LGPL-2.1-or-later
"""Delete a sheet note from a native drawing on Save As (Contents/Definition, KeyWords).

The inverse of addnote (measured there on drw-witness-03 W06 against W00, five drawings): a sheet note is one item
of the sheet's Detail Folder list, a moDisplayNote_c object holding its 23 children (one moTextDataChar_c per
character). Deleting it removes that item's bytes, takes 1 off the list count and renumbers every later object
reference (mfc insert). The per-sheet annotation counter (last moView_c u32 at +153) is not lowered: it counts
notes ever made, as SOLIDWORKS's DetailItem numbers do. KeyWords loses the note's <Note> element; the display
and view caches are dropped so SOLIDWORKS rebuilds them on open. Only plain one-line-or-more sheet notes on a
sheet of the drawing (each sheet has its own list); notes inside views, balloons and notes something else refers to are refused.
"""
from xml.sax.saxutils import escape

from ..sldasm import container
from . import addnote, caches, reader
from .mfc import insert, renumber

DEFINITION = "Contents/Definition"


class DeleteNoteError(ValueError):
    pass


def _require(ok, why):
    if not ok:
        raise DeleteNoteError(why)


def _note_items(r, definition):
    """[(count offset, [(tag offset, end offset)])] of every sheet's own note items (one entry per sheet)."""
    out = []
    try:
        for sheet in addnote.sheets(r):
            df, count_at, P = addnote.sheet_folder(r, sheet)
            starts = {o: oi for oi, (c, o) in r.objects.items()}
            at, items = count_at + 2, []
            while at < P:
                oi = starts[at]
                if r.objects[oi][0] == "moDisplayNote_c":
                    items.append((at, r.ends[oi]))
                at = r.ends[oi]
            out.append((count_at, items))
    except addnote.AddNoteError as e:
        raise DeleteNoteError(str(e))
    return out


def _view_note_items(r, definition, also=()):
    """[(count offset, [(tag offset, end offset)])] of the notes that belong to a view (drw-e2e-10: a view's own
    Detail Folder lists its notes first, right after a u16 count, then 30 bytes and the view's profile list).
    ``also``: other display classes that may share the list (ann-witness-09: the view's symbols follow its notes);
    only the notes are returned."""
    out, d = [], definition
    starts = {o: oi for oi, (c, o) in r.objects.items()}
    for vi, (vc, vo) in r.objects.items():
        if not vc.endswith("View") or vc == "moDrSheet":
            continue
        dfs = sorted((o, oi) for oi, (c, o) in r.objects.items() if c == "moDetailFolder_c" and vo < o < r.ends[vi])
        if not dfs:
            continue
        df_at, df = dfs[0]
        notes = sorted(o for oi, (c, o) in r.objects.items() if c == "moDisplayNote_c" and df_at < o < r.ends[df])
        if not notes:
            continue
        count_at = notes[0] - 2
        count = int.from_bytes(d[count_at:count_at + 2], "little")
        at, items = count_at + 2, []
        while len(items) < count and at in starts:
            oi = starts[at]
            items.append((at, r.ends[oi]))
            at = r.ends[oi]
        ok = len(items) == count and all(r.objects[starts[a]][0] == "moDisplayNote_c" for a, _b in items)
        if ok and also:
            # 15 more typed lists follow (ann-witness-09: GD&T frames, finish symbols, datum tags, ...): each empty,
            # or holding only ``also`` classes; with none at all they are the 30 zero bytes below
            for _k in range(15):
                n = int.from_bytes(d[at:at + 2], "little")
                at += 2
                for _i in range(n):
                    if at not in starts or r.objects[starts[at]][0] not in also:
                        ok = False
                        break
                    at = r.ends[starts[at]]
                if not ok:
                    break
        elif ok:
            ok = d[at:at + 30] == bytes(30)
        _require(ok, "the notes of a view are not the measured layout")
        out.append((count_at, items))
    return out


def view_notes(definition, texts):
    """The ``texts`` whose record is NOT in the sheet's own note list (a note that belongs to a view, or anything
    else), or None when this drawing's layout cannot be walked (then nothing is known either way)."""
    try:
        r = renumber.walk(definition)
        items = [it for _count_at, its in _note_items(r, definition) for it in its]
    except Exception:
        return None
    return [t for t in texts
            if not any(definition.find(reader._cstring_bytes(t), a, b) >= 0 for a, b in items)]


def definition_delete_note(definition, text, in_views=False):
    """New Definition without the sheet note whose text is ``text`` (or, with ``in_views``, a note that belongs to
    a view: viewnote.ENABLED)."""
    try:
        r = renumber.walk(definition)
    except Exception as e:
        raise DeleteNoteError("drawing layout not supported yet (%s)" % e)
    why = addnote.unchecked_layout(r)
    _require(why is None, "notes are not deleted yet on drawings with %s" % why)
    tokens = [reader._cstring_bytes(line) for line in [text]]
    lists = _note_items(r, definition) + (_view_note_items(r, definition) if in_views else [])
    hits = [(count_at, a, b) for count_at, items in lists for a, b in items
            if all(definition.find(t, a, b) >= 0 for t in tokens)]
    _require(hits, "note %r is not a sheet note of this drawing" % text)
    _require(len(hits) == 1, "%d sheet notes read %r; delete them one at a time in SOLIDWORKS" % (len(hits), text))
    count_at, a, b = hits[0]
    count = int.from_bytes(definition[count_at:count_at + 2], "little")
    edits = [(count_at, 2, (count - 1).to_bytes(2, "little"))]
    try:
        out = insert.rebuild(definition, r, [dict(offset=a, replace=b - a, block=b"", sites=[], host={})], edits)
    except Exception as e:
        raise DeleteNoteError("note %r is still used by another object (%s)" % (text, e))
    renumber.walk(out)
    return out


def keywords_delete_note(raw, text):
    body = raw[1:].decode("utf-8")
    el = "<Note>%s</Note>" % escape(text)
    _require(body.count(el) == 1, "note %r: searchable copy not found" % text)
    return raw[:1] + body.replace(el, "", 1).encode("utf-8")


def delete_note(raw, text, in_views=False):
    """Bytes of the .slddrw ``raw`` without the sheet note ``text`` (``in_views``: or a view's note)."""
    arch = container.parse(raw)
    repl = {DEFINITION: definition_delete_note(arch.get(DEFINITION), text, in_views)}
    kw = arch.get(caches.KEYWORDS)
    if kw is not None:
        repl[caches.KEYWORDS] = keywords_delete_note(kw, text)
    return caches.added_view_payload(raw, repl)
