# SPDX-License-Identifier: LGPL-2.1-or-later
"""Note text edits that change the number of characters, on native Save As (.SLDDRW).

Measured on SOLIDWORKS 2024 saves (drw-witness-01 W04 note longer, W05 note shorter, against W00): every
character is one moTextDataChar_c object (40 bytes; the first one also carries the class declaration), so a
longer or shorter note adds or removes archive objects and every later object reference is renumbered (the mfc
walker/insert, as for added views and notes). Besides the glyph objects, SOLIDWORKS changes:
  - both counted text strings (moGenericText_c and moNoteData_c);
  - the suObArray count (u16, its first field) holding the line (characters + 1) and the line head's last index
    (characters - 1, its second field) and its width total (float32, its fourth field);
  - the moSketchBlockMgr_c field that holds its own object index (renumber.SELF_INDEX).
The searchable copy in KeyWords gets the new text; the display caches are dropped and SOLIDWORKS rebuilds
them on open (as for added notes). Widths: the note font's advance table (textedit), scaled as the note is.
"""
import struct

from ..sldasm import container
from . import caches, reader, textedit
from .mfc import insert, renumber

DEFINITION = "Contents/Definition"


class NoteResizeError(ValueError):
    pass


def _require(ok, why):
    if not ok:
        raise NoteResizeError(why)


def _owner(r, at, name):
    """Index and tag offset of the last object of class ``name`` that starts before ``at``."""
    best = None
    for oi, (c, o) in r.objects.items():
        if c == name and o < at and (best is None or o > best[1]):
            best = (oi, o)
    return best


def _body(data, tag):
    """Offset of an object's first field: after the long class tag (first object of its class: ffff, schema,
    name) or after the short 2-byte class reference used by every later one."""
    if data[tag:tag + 2] == b"\xff\xff":
        return tag + 6 + struct.unpack_from("<H", data, tag + 4)[0]
    return tag + 2


def _glyphs(definition, glyph, text):
    rows = [textedit.GLYPH.unpack_from(definition, glyph + 40 * k) for k in range(len(text) - 1)]
    end = glyph + 40 * (len(text) - 1) + 2
    _require(all(row[0] == ord(c) and row[2] == row[3] == k + 1 for k, (row, c) in enumerate(zip(rows, text)))
             and struct.unpack_from("<H", definition, end - 2)[0] == ord(text[-1]),
             "Note %r: glyph array does not spell the note" % text)
    return rows, end


def definition_resize_note(definition, old, new):
    """New Definition with note ``old`` rewritten as ``new`` (any length, one line)."""
    try:
        r = renumber.walk(definition)
    except Exception as e:
        raise NoteResizeError("drawing layout not supported yet (%s)" % e)
    from .addnote import unchecked_layout
    why = unchecked_layout(r)
    _require(why is None, "note length changes are not saved yet on drawings with %s" % why)
    token = reader._cstring_bytes(old)
    hits = [i for i in range(len(definition)) if definition.startswith(token, i)]
    _require(len(hits) == 2, "Note %r: expected its two stored text records" % old)
    _require(len(old) >= 2 and len(new) >= 1, "Note %r: too short to edit" % old)
    glyph = textedit._glyph_start(definition, hits[0] + len(token), old)
    _require(glyph is not None and glyph < hits[1], "Note %r: glyph array not found" % old)
    rows, end = _glyphs(definition, glyph, old)
    tag, font, ascent, descent = rows[0][1], rows[0][4], rows[0][6], rows[0][7]
    _require(all(row[1] == tag and row[4] == font and row[6] == ascent and row[7] == descent for row in rows),
             "Note %r: mixed fonts in one note are not edited yet" % old)
    widths_old = [struct.unpack_from("<f", definition, glyph - 24)[0]] + [row[5] for row in rows]
    k = float("%.6g" % ascent) / 720
    if abs(textedit._f32(textedit.ADVANCES[old[0]] * k) - widths_old[0]) > 2e-8:
        k = widths_old[0] / textedit.ADVANCES[old[0]]
    _require(all(c in textedit.ADVANCES for c in old)
             and all(abs(w - textedit._f32(textedit.ADVANCES[c] * k)) < 2e-8 for w, c in zip(widths_old, old)),
             "Note %r: the note font is not the measured default font" % old)
    known = dict(zip(old, widths_old))
    widths = [known.get(c, textedit._f32(textedit.ADVANCES[c] * k)) for c in new]
    total_old = textedit._f32(sum(widths_old))
    total = textedit._f32(sum(widths))

    # line array and line head right before the glyphs
    arr = _owner(r, glyph, "suObArray")
    head = _owner(r, glyph, "moTextDataLineHead_c")
    _require(arr is not None and head is not None and arr[1] < head[1] < glyph, "Note %r: text line not found" % old)
    a_cnt = _body(definition, arr[1])
    h_last = _body(definition, head[1]) + 4
    h_tot = h_last + 8
    _require(struct.unpack_from("<H", definition, a_cnt)[0] == len(old) + 1
             and struct.unpack_from("<I", definition, h_last)[0] == len(old) - 1
             and abs(struct.unpack_from("<f", definition, h_tot)[0] - total_old) < 2e-8,
             "Note %r: line counts do not match the text" % old)

    block = bytearray(textedit._glyph_array(new, widths, k, font, ascent, descent, tag))
    sites = [(2 + 40 * i, "class:moTextDataChar_c") for i in range(len(new) - 1)]
    new_token = reader._cstring_bytes(new)
    inserts = [dict(offset=at, replace=len(token), block=new_token, sites=[], host={}) for at in hits]
    inserts.append(dict(offset=glyph, replace=end - glyph, block=bytes(block), sites=sites, host={}))
    edits = [(a_cnt, 2, struct.pack("<H", len(new) + 1)), (h_last, 4, struct.pack("<I", len(new) - 1)),
             (h_tot, 4, struct.pack("<f", total)), (glyph - 24, 4, struct.pack("<f", widths[0]))]
    out = insert.rebuild(definition, r, inserts, edits)
    renumber.walk(out)
    return out


def resize_note(raw, old, new):
    """Bytes of the .slddrw ``raw`` with sheet note ``old`` changed to ``new`` (a different number of characters)."""
    _require(new == new.strip() and new and "\n" not in new, "use one line of plain text without leading or trailing spaces")
    _require(len(new) < 0xFF, "note too long")
    _require(all(c in textedit.ADVANCES for c in new), "use letters, digits and common punctuation (%s)"
             % "".join(sorted(set(c for c in new if c not in textedit.ADVANCES))))
    arch = container.parse(raw)
    definition = definition_resize_note(arch.get(DEFINITION), old, new)
    kw = arch.get(caches.KEYWORDS)
    repl = {DEFINITION: definition}
    if kw is not None:
        from xml.sax.saxutils import escape
        tag_old = ("<Note>%s</Note>" % escape(old)).encode("utf-8")
        _require(kw.count(tag_old) == 1, "Note %r: searchable copy not found" % old)
        repl[caches.KEYWORDS] = kw.replace(tag_old, ("<Note>%s</Note>" % escape(new)).encode("utf-8"))
    return caches.added_view_payload(raw, repl)
