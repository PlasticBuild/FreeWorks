# SPDX-License-Identifier: LGPL-2.1-or-later
"""Note text edits for the general drawing writer (same number of characters).

A plain note stores its text in five places (measured on SOLIDWORKS 2024 saves, same as the earlier
two-sheet family, re-checked on three more drawings): two counted strings in Contents/Definition, a
glyph array after the first one (one 40-byte record per character but the last, then the last character),
the text width sums near the glyph array, the display-list copy with one width per character, and the
searchable XML. Each glyph is an archive object, so a different number of characters renumbers every later
object reference; that needs the object-stream walker and is refused here.

Character widths come from the default note font's advance table (measured), scaled by the factor
the note already uses, so other text heights work too.
"""

import struct
from itertools import accumulate
from xml.sax.saxutils import escape

from . import reader

KEYWORDS = reader.KEYWORDS
DEFINITION = reader.DEFINITION
DISPLAY = "Contents/DisplayLists"

ADVANCES = dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ", (
    710, 551, 780, 714, 515, 465, 837, 656, 217, 463, 567, 443, 882,
    710, 834, 568, 836, 583, 478, 409, 629, 674, 922, 585, 568, 461)))
ADVANCES.update(zip("abcdefghijklmnopqrstuvwxyz", (
    656, 655, 621, 658, 624, 301, 646, 585, 192, 195, 482, 192, 900,
    585, 629, 655, 655, 289, 373, 325, 584, 532, 798, 461, 515, 408)))
ADVANCES.update(dict.fromkeys("0123456789", 532))
ADVANCES.update({" ": 266, ":": 266, "!": 283, "-": 319, ".": 266, ",": 266, "/": 420})
ADVANCES.update({"?": 567, "+": 582, "_": 480, "(": 354, ")": 354, "[": 337, "]": 337})
GLYPH = struct.Struct("<HHII4f6xf2x")


class TextRefused(ValueError):
    pass


def _require(ok, why):
    if not ok:
        raise TextRefused(why)


def _f32(v):
    return struct.unpack("<f", struct.pack("<f", v))[0]


def _glyph_start(definition, after, text):
    first = struct.pack("<H", ord(text[0]))
    for i in range(after, min(after + 2000, len(definition) - 12)):
        if (definition[i:i + 2] == first and definition[i + 3] == 0x80
                and struct.unpack_from("<II", definition, i + 4) == (1, 1)):
            return i
    return None


def _glyph_array(text, widths, k, font, ascent, descent, tag):
    """SOLIDWORKS's glyph records: character i, the advance of character i+1 and the running position
    (the stored float32 widths summed in double and rounded once: 50 of 50 records on four SOLIDWORKS notes;
    integer advances times k missed 5)."""
    out = bytearray()
    run = 0.0
    for index, char in enumerate(text[:-1], 1):
        run += widths[index - 1]
        out += GLYPH.pack(ord(char), tag, index, index, font, widths[index], ascent, descent, run)
    out += struct.pack("<H", ord(text[-1]))
    return bytes(out)


def read_note(definition, display, text):
    """The stored pieces of one note, checked against each other."""
    token = reader._cstring_bytes(text)
    hits = [i for i in range(len(definition)) if definition.startswith(token, i)]
    _require(len(hits) == 2, "Note %r: expected its two stored text records" % text)
    _require(len(text) >= 2, "Note %r: too short to edit" % text)
    glyph = _glyph_start(definition, hits[0] + len(token), text)
    _require(glyph is not None and glyph < hits[1], "Note %r: glyph array not found" % text)
    end = glyph + 40 * (len(text) - 1) + 2
    rows = [GLYPH.unpack_from(definition, glyph + 40 * k) for k in range(len(text) - 1)]
    _require(all(r[0] == ord(c) and r[2] == r[3] == k + 1 for k, (r, c) in enumerate(zip(rows, text)))
             and struct.unpack_from("<H", definition, end - 2)[0] == ord(text[-1]),
             "Note %r: glyph array does not spell the note" % text)
    tag, font, ascent, descent = rows[0][1], rows[0][4], rows[0][6], rows[0][7]
    widths = [rows[0][8]] + [r[5] for r in rows]
    _require(all(r[1] == tag and r[4] == font and r[6] == ascent and r[7] == descent for r in rows),
             "Note %r: mixed fonts in one note are not edited yet" % text)
    _require(all(c in ADVANCES for c in text), "Note %r: characters outside the measured font" % text)
    # metres per font unit: the text height (stored as float32, typed in decimal) over 720 units
    k = float("%.6g" % ascent) / 720
    if abs(_f32(ADVANCES[text[0]] * k) - widths[0]) > 2e-8:
        k = widths[0] / ADVANCES[text[0]]
    _require(all(abs(w - _f32(ADVANCES[c] * k)) < 2e-8 for w, c in zip(widths, text)),
             "Note %r: the note font is not the measured default font" % text)
    lo = max(0, glyph - 600)
    totals_d = []
    for i in range(lo, glyph - 7):
        d = struct.unpack_from("<d", definition, i)[0]
        if abs(d - sum(widths)) < 2e-8 and _f32(d) == d:
            totals_d.append(i)
    _require(len(totals_d) == 1, "Note %r: text width total not found" % text)
    total = struct.unpack_from("<d", definition, totals_d[0])[0]
    totals_f = [i for i in range(lo, glyph) if definition[i:i + 4] == struct.pack("<f", total)]
    _require(totals_f and definition[glyph - 24:glyph - 20] == struct.pack("<f", widths[0]),
             "Note %r: text width fields not found" % text)
    shown = display.find(token)
    _require(shown >= 0 and display.count(token) == 1, "Note %r: display copy not found" % text)
    after = shown + len(token)
    _require(struct.unpack_from("<HI", display, after) == (1, len(text))
             and all(abs(a - b) < 2e-8 for a, b in zip(struct.unpack_from("<%df" % len(text), display, after + 6), widths)),
             "Note %r: display widths disagree" % text)
    return {"token": token, "hits": hits, "glyph": glyph, "end": end, "tag": tag, "font": font,
            "ascent": ascent, "descent": descent, "k": k, "totals_f": totals_f, "totals_d": totals_d[0],
            "display": shown, "total": total, "known": dict(zip(text, widths))}


def plan_note_text(streams, old, new):
    """Byte edits (stream, offset, old bytes, new bytes) and the new searchable XML."""
    _require(old != new, "Note text unchanged")
    _require(new == new.strip() and "\n" not in new, "Use one line of plain text without leading or trailing spaces")
    _require(len(new) == len(old),
             "Changing the number of characters in a note (%d to %d) is not saved as SOLIDWORKS yet; "
             "keep it %d characters or save as FreeCAD" % (len(old), len(new), len(old)))
    _require(all(c in ADVANCES for c in new), "Use letters, digits and common punctuation (%s)"
             % "".join(sorted(set(c for c in new if c not in ADVANCES))))
    definition, display = streams[DEFINITION], streams[DISPLAY]
    n = read_note(definition, display, old)
    # a character the note already has keeps its stored width (SOLIDWORKS measures each to within a bit)
    widths = [n["known"].get(c, _f32(ADVANCES[c] * n["k"])) for c in new]
    total = _f32(sum(widths))
    old_total = n["total"]
    token = reader._cstring_bytes(new)
    edits = [(DEFINITION, at, n["token"], token) for at in n["hits"]]
    glyphs = _glyph_array(new, widths, n["k"], n["font"], n["ascent"], n["descent"], n["tag"])
    edits.append((DEFINITION, n["glyph"], definition[n["glyph"]:n["end"]], glyphs))
    edits += [(DEFINITION, at, struct.pack("<f", old_total), struct.pack("<f", total)) for at in n["totals_f"]]
    edits.append((DEFINITION, n["totals_d"], struct.pack("<d", old_total), struct.pack("<d", total)))
    edits.append((DEFINITION, n["glyph"] - 24, definition[n["glyph"] - 24:n["glyph"] - 20], struct.pack("<f", widths[0])))
    shown = n["display"]
    edits.append((DISPLAY, shown, n["token"], token))
    edits.append((DISPLAY, shown + len(token) + 6, display[shown + len(token) + 6:shown + len(token) + 6 + 4 * len(new)],
                  struct.pack("<%df" % len(new), *widths)))
    keywords = streams[KEYWORDS]
    tag_old = ("<Note>%s</Note>" % escape(old)).encode("utf-8")
    _require(keywords.count(tag_old) == 1, "Note %r: searchable copy not found" % old)
    new_keywords = keywords.replace(tag_old, ("<Note>%s</Note>" % escape(new)).encode("utf-8"))
    return edits, new_keywords
