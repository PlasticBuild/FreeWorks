# SPDX-License-Identifier: LGPL-2.1-or-later
"""Add a sheet note to a native drawing on Save As (Contents/Definition, KeyWords).

Measured on drw-witness-03 W06 ("FW ADDED NOTE" at (40, 30) mm on the sheet) against W00 on five drawings:
SOLIDWORKS 2024 inserts one 24-object block (moDisplayNote_c ... moFavoriteHandle_c, one moTextDataChar_c
per character) at the end of the sheet's Detail Folder item list, right before its 110 bytes of settings,
and adds 1 to the list count. Rebuilding W06 from W00 with this block reproduces SOLIDWORKS's stream to the
byte, except topology counters SOLIDWORKS recounts on every save and one per-sheet annotation counter:
the last moView_c's u32 at +153, which the note also stores (old value) and which goes up by one.
The note is named DetailItem<n> (one more than the highest DetailItem number in the drawing).
KeyWords gets <Note>text</Note> after the feature list. The display and view caches are dropped so
SOLIDWORKS rebuilds them on open (as for added views).

Template: data/note_w06.bin, the MkPin-L05 W06 block with every class tag as a 2-byte placeholder.
"""

import re
import struct
from pathlib import Path
from xml.sax.saxutils import escape

from ..sldasm import container
from . import caches, textedit
from .mfc import insert, renumber

DEFINITION = "Contents/Definition"
_TEMPLATE = Path(__file__).with_name("data") / "note_w06.bin"

T_TEXT = "FW ADDED NOTE"
T_NAME_AT, T_NAME = 96, "DetailItem2"
T_TEXT1_AT, T_TEXT2_AT = 269, 1773
T_POS_AT = 299                     # x, y on the sheet (m), right after the first text
T_TOTAL_D_AT = 381                 # text width (double)
T_ARRAY_COUNT_AT = 431             # suObArray count: characters + 1
T_LINE_LAST_AT, T_LINE_TOTAL_AT = 439, 447   # line head: last character index, text width (float)
T_GLYPH_AT = 583                   # first moTextDataChar_c tag; 40 bytes per character
T_COUNTER_AT = 1276                # the sheet's annotation counter before this note
T_ATTACH_AT = 150                  # attach point (x, y, z) SOLIDWORKS keeps for the note
T_DIR_AT = 1731                    # unit vector attach -> note (x, y; z kept) and its length at +24
SITES = [(0, "class:moDisplayNote_c"), (4, "obj:sheet_df"), (8, "class:moCompNote_c"),
         (92, "class:moNoteData_c"), (94, "class:moNodeName_c"), (144, "obj:sheet_df"),
         (148, "class:moAbsolutePoint_c"), (267, "class:moGenericText_c"), (427, "class:moGenTextDataList_c"),
         (429, "class:suObArray"), (433, "class:moTextDataLineHead_c"), (1143, "obj:self@0"),
         (1328, "class:moAttachPointData_c"), (1841, "class:moFavoriteHandle_c")]
SCHEMAS = {"moDisplayNote_c": 1, "moCompNote_c": 1, "moNoteData_c": 1, "moAbsolutePoint_c": 1,
           "moGenericText_c": 1, "moGenTextDataList_c": 1, "suObArray": 1, "moTextDataLineHead_c": 1,
           "moTextDataChar_c": 1, "moAttachPointData_c": 1, "moFavoriteHandle_c": 1}
SETTINGS = 110                     # bytes after the item list of a sheet's Detail Folder
COUNTER_AT = 153                   # in the last moView_c


class AddNoteError(ValueError):
    pass


def _require(ok, why):
    if not ok:
        raise AddNoteError(why)


def _cs(text):
    return b"\xff\xfe\xff" + bytes([len(text)]) + text.encode("utf-16le")


# Layouts whose note inserts/deletes are not checked in SOLIDWORKS yet: section views (they walk since
# slddrwsect050, but no SOLIDWORKS witness or check of a note edit on them exists).
UNCHECKED_CLASSES = {"moSectionAssem_c": "section views",
                     # walk since slddrwannwalk050 (annotation ladder), edits not checked in SOLIDWORKS yet
                     "moHoleWizardInfo_c": "assembly views", "sgExtEnt_c": "center lines on model edges",
                     # walk since slddrwannwalk2-050 (annotation ladder A06-A10), edits not checked yet
                     "moCompGtol_c": "geometric tolerances", "moDatumTag_c": "datum feature symbols",
                     "moDisplayBomTable_c": "BOM tables", "moBomFeat_c": "BOM tables",
                     "moDisplayRevisionTable_c": "revision tables",
                     "moDisplayBalloonNote_c": "balloons",
                     # a broken-out view keeps the part's own model inside the drawing, read by tags only: an edit
                     # that adds or removes objects before it can leave its inner references stale (SOLIDWORKS
                     # refused a detail and a section there with 0x200000; drwbonote-e2e-01 for notes and views)
                     "moBreakoutSectionPart_c": "broken-out views"}


# A note added on any sheet of a drawing with several: the inserted block was checked against SOLIDWORKS's own
# sheet-2 note (witness Multi-Sheet-Control W00: delete it, add it back, same layout, only name, counter, text
# metrics and leader values differ, as on sheet 1). On since drw-e2e-11 (PASS) and SOLIDWORKS's own adds M02 (sheet 2)
# and M07 (sheet 1): our insert on M00 has their length and object trace (M02: every reference too; M07: all but
# the active-sheet pointer SOLIDWORKS moves when it switches sheets); drw-e2e-15 opens our own adds.
MULTISHEET_CHECKED = True


def unchecked_layout(r):
    """A plain reason when the walked drawing holds a layout note edits are not checked on, else None."""
    have = {c for c, _o in r.objects.values()}
    hits = list(dict.fromkeys(why for c, why in UNCHECKED_CLASSES.items() if c in have))
    # views of two models (they walk since slddrwmodels050; inserts and the model entity list were measured
    # on one-model drawings only)
    if sum(c == "moReferenceModel_c" for c, _o in r.objects.values()) > 1:
        hits.append("views of more than one model")
    if "assembly views" not in hits and any(kind == 3 for _o, kind, _p, _t in getattr(r, "ext", [])):
        hits.append("assembly views")
    # kinds the walk reads but no SOLIDWORKS witness has checked under a structural edit (renumber.UNVERIFIED,
    # slddrwunver050; the same refusal as cmarkedit). Every flow that renumbers calls this: addnote, delnote,
    # noteresize, addview, delview.
    for why in renumber.unverified(r):
        if why not in hits and not any(why.rstrip("s") in h or h.rstrip("s") in why for h in hits):
            hits.append(why)
    return ", ".join(hits) if hits else None


def sheets(r):
    """moDrSheet object indexes in stream order."""
    return [oi for _o, oi in sorted((o, oi) for oi, (c, o) in r.objects.items() if c == "moDrSheet")]


def sheet_names(r):
    """{moDrSheet object index: sheet name} (the name is the first CString of the sheet's moNodeName_c)."""
    out, d = {}, r.d
    trace = sorted(r.trace)
    for i, (at, name, oi) in enumerate(trace):
        if name != "moDrSheet" or i + 1 >= len(trace) or trace[i + 1][1] != "moNodeName_c":
            continue
        p = trace[i + 1][0]
        p += 6 + struct.unpack_from("<H", d, p + 4)[0] if d[p:p + 2] == b"\xff\xff" else 2
        if d[p:p + 3] == b"\xff\xfe\xff":
            n = d[p + 3]
            out[oi] = d[p + 4:p + 4 + 2 * n].decode("utf-16le")
    return out


def sheet_by_name(r, name):
    """The moDrSheet object index of the sheet called ``name``."""
    hits = [oi for oi, n in sheet_names(r).items() if n == name]
    _require(len(hits) == 1, "sheet %r not found" % name)
    return hits[0]


def sheet_folder(r, sheet=None):
    """(Detail Folder index, count offset, insertion offset) of a sheet's own Detail Folder: the only sheet's,
    or ``sheet`` (a moDrSheet object index from sheets(r)) on a drawing with several."""
    all_sheets = sheets(r)
    if sheet is None:
        _require(len(all_sheets) == 1, "notes are added on single-sheet drawings only")
        sheet = all_sheets[0]
    _require(sheet in all_sheets, "sheet not found")
    s_at, s_end = r.objects[sheet][1], r.ends[sheet]
    views = [(r.objects[oi][1], r.ends[oi]) for oi, (c, o) in r.objects.items()
             if c.endswith("View") and s_at <= o < s_end]
    dfs = sorted((o, oi) for oi, (c, o) in r.objects.items() if c == "moDetailFolder_c" and s_at < o < s_end
                 and not any(a <= o < b for a, b in views))
    _require(dfs, "the sheet's annotation folder was not found")
    df = dfs[0][1]
    end = r.ends[df]
    P = end - SETTINGS
    notes = sorted(o for oi, (c, o) in r.objects.items() if c == "moDisplayNote_c" and r.objects[df][1] < o < P)
    count_at = (notes[0] if notes else P) - 2
    count = struct.unpack_from("<H", r.d, count_at)[0]
    # the items must chain exactly from the count to the settings
    at, n = count_at + 2, 0
    starts = {o: oi for oi, (c, o) in r.objects.items()}
    while at < P and at in starts:
        at = r.ends[starts[at]]; n += 1
    _require(at == P and n == count, "the sheet's annotation list is not the measured layout")
    return df, count_at, P


def _last_view_counter(r):
    last = max((o, oi) for oi, (c, o) in r.objects.items() if c == "moView_c")
    return last[0] + COUNTER_AT


T_HEAD_AT = 433                    # moTextDataLineHead_c: 150 bytes, then that line's characters
T_HEIGHT_AT = T_TOTAL_D_AT + 8     # text height (double): one line's height times the number of lines
MULTILINE = True                   # notes of several lines: measured on ann-ladder A04 (SOLIDWORKS's own two-line
                                   # note); ON since drw-e2e-19 passed (SOLIDWORKS opened our 1/2/3-line notes 12/12)


def note_block(text, position, name, counter):
    """(block, sites) for one note; text: characters from the measured font, lines separated by "\n".

    Several lines (ann-ladder A04 "FW LINE ONE\nFW LINE TWO", SOLIDWORKS 2024): one line head per line, each
    followed by its characters; a character's index counts the line breaks too (line 2 of that note starts at
    12), its running position starts again at 0 on each line; a line head holds its first and last index (the
    last one is the line break's, or the last character's on the last line) and its width; the text width is the
    widest line's, the height one line's times the number of lines; the item count is characters + lines. The
    stored text keeps "\n" (KeyWords: "\r\n")."""
    lines = text.split("\n")
    t = bytearray(_TEMPLATE.read_bytes())
    _require(t[T_TEXT1_AT:T_TEXT1_AT + 4 + 2 * len(T_TEXT)] == _cs(T_TEXT), "note template damaged")
    k = textedit.ADVANCES  # font units per character
    rec = struct.unpack_from("<4f", t, T_GLYPH_AT + 10)            # font, width0, ascent, descent
    # metres per font unit, as textedit measures it: the text height (float32, typed in decimal) over 720
    scale = float("%.6g" % rec[2]) / 720
    _require(abs(textedit._f32(k[T_TEXT[0]] * scale) - rec[1]) < 2e-8, "note template font changed")
    head = bytes(t[T_HEAD_AT:T_GLYPH_AT])
    glyphs, sites, index, widest = bytearray(), [], 0, 0.0
    for n, line in enumerate(lines):
        widths = [textedit._f32(k[c] * scale) for c in line]
        total = textedit._f32(sum(widths))
        if len(lines) > 1:               # A04: each line's width is summed in float32, character by character
            total = 0.0
            for w in widths:
                total = textedit._f32(total + w)
        widest = max(widest, total)
        h = bytearray(head)
        last = index + len(line) - (1 if n == len(lines) - 1 else 0)
        struct.pack_into("<II", h, 2, index, last)
        struct.pack_into("<f", h, T_LINE_TOTAL_AT - T_HEAD_AT, total)
        sites.append((len(glyphs), "class:moTextDataLineHead_c"))
        glyphs += h
        run = 0.0
        for j, c in enumerate(line):
            i = index + j
            sites.append((len(glyphs), "class:moTextDataChar_c"))
            # running position: the stored float32 widths summed in double, rounded once (textedit._glyph_array)
            glyphs += struct.pack("<HII4f6xf2xH", 0, i, i, rec[0], widths[j], rec[2], rec[3], textedit._f32(run), ord(c))
            run += widths[j]
        index += len(line) + 1
    struct.pack_into("<2d", t, T_POS_AT, position[0], position[1])
    struct.pack_into("<d", t, T_TOTAL_D_AT, widest)
    if len(lines) > 1:
        struct.pack_into("<d", t, T_HEIGHT_AT, struct.unpack_from("<d", t, T_HEIGHT_AT)[0] * len(lines))
    struct.pack_into("<H", t, T_ARRAY_COUNT_AT, len(text) - (len(lines) - 1) + len(lines))
    struct.pack_into("<I", t, T_COUNTER_AT, counter)
    ax, ay, _az = struct.unpack_from("<3d", t, T_ATTACH_AT)
    dx, dy = position[0] - ax, position[1] - ay
    L = (dx * dx + dy * dy) ** 0.5
    if L > 0:
        struct.pack_into("<2d", t, T_DIR_AT, dx / L, dy / L)
        struct.pack_into("<d", t, T_DIR_AT + 24, L)
    glyph_end = T_GLYPH_AT + 40 * len(T_TEXT)
    pieces = [  # (template start, template end, new bytes, sites inside new bytes)
        (T_NAME_AT, T_NAME_AT + 4 + 2 * len(T_NAME), _cs(name), []),
        (T_TEXT1_AT, T_TEXT1_AT + 4 + 2 * len(T_TEXT), _cs(text), []),
        (T_HEAD_AT, glyph_end, bytes(glyphs), sites),
        (T_TEXT2_AT, T_TEXT2_AT + 4 + 2 * len(T_TEXT), _cs(text), []),
    ]
    out, cur, delta, new_sites = bytearray(), 0, [], []
    for a, b, new, inner in pieces:
        out += t[cur:a]
        new_sites += [(len(out) + o, s) for o, s in inner]
        delta.append((b, len(new) - (b - a)))
        out += new; cur = b
    out += t[cur:]

    def moved(o):
        return o + sum(d for b, d in delta if b <= o)
    new_sites += [(moved(o), s if not s.startswith("obj:self@") else "obj:self@%d" % moved(int(s[9:])))
                  for o, s in SITES if o != T_HEAD_AT]
    return bytes(out), sorted(new_sites)


def definition_add_note(definition, text, position, sheet=None):
    """New Definition with one more note on the only sheet, or on the sheet called ``sheet``. On a drawing
    with several sheets the note name (DetailItemN) and the annotation counter are the drawing's (one of each
    for all sheets, measured on witness Multi-Sheet-Control W00: items 2 and 4, one counter)."""
    try:
        r = renumber.walk(definition)
    except Exception as e:
        raise AddNoteError("drawing layout not supported yet (%s)" % e)
    why = unchecked_layout(r)
    _require(why is None, "notes are not added yet on drawings with %s" % why)
    if sheet is not None and len(sheets(r)) == 1:
        sheet = None                     # the only sheet, whatever its name
    _require(len(sheets(r)) == 1 or MULTISHEET_CHECKED, "notes added on drawings with several sheets wait for a "
             "SOLIDWORKS check of the same edit")
    df, count_at, P = sheet_folder(r, None if sheet is None else sheet_by_name(r, sheet))
    names = [int(n) for n in re.findall(r"DetailItem(\d+)", definition.decode("utf-16le", "ignore") +
                                            definition[1:].decode("utf-16le", "ignore"))]
    name = "DetailItem%d" % (max(names, default=0) + 1)
    c_at = _last_view_counter(r)
    counter = struct.unpack_from("<I", definition, c_at)[0]
    _require(counter < 0x10000, "the sheet's annotation counter is not the measured layout")
    block, sites = note_block(text, position, name, counter)
    edits = [(count_at, 2, struct.pack("<H", struct.unpack_from("<H", definition, count_at)[0] + 1)),
             (c_at, 4, struct.pack("<I", counter + 1))]
    out = insert.rebuild(definition, r, [dict(offset=P, block=block, sites=sites, host={"obj:sheet_df": df})],
                         edits, SCHEMAS)
    renumber.walk(out)
    return out, name


def keywords_add_note(raw, text):
    body = raw[1:].decode("utf-8")
    el = "<Note>%s</Note>" % escape(text.replace("\n", "\r\n"))
    notes = [m.end() for m in re.finditer(r"<Note>[^<]*</Note>", body)]
    if notes:
        at = notes[-1]
    else:
        feats = [m.end() for m in re.finditer(r"<Feature [^>]*/>", body)]
        _require(feats, "KeyWords has no feature list")
        at = feats[-1]
    return raw[:1] + (body[:at] + el + body[at:]).encode("utf-8")


def add_note(raw, text, position, sheet=None):
    """Bytes of the .slddrw ``raw`` with one more sheet note: text (one line), position (x, y) sheet metres, on
    the sheet called ``sheet`` (needed when the drawing has several)."""
    _require(text and text == text.strip() and ("\n" not in text or MULTILINE), "use one line of plain text")
    _require(all(line and line == line.strip() for line in text.split("\n")), "use lines of plain text, none empty")
    _require(len(text) < 0xFF, "note too long")
    _require(all(c in textedit.ADVANCES for c in text.replace("\n", "")), "use letters, digits and common punctuation (%s)"
             % "".join(sorted(set(c for c in text if c not in textedit.ADVANCES))))
    arch = container.parse(raw)
    definition, name = definition_add_note(arch.get(DEFINITION), text, position, sheet)
    repl = {DEFINITION: definition, caches.KEYWORDS: keywords_add_note(arch.get(caches.KEYWORDS), text)}
    return caches.added_view_payload(raw, repl)
