# SPDX-License-Identifier: LGPL-2.1-or-later
"""Native Save As for two label edits: a detail / section view's label letter, and a view's name.

Measured on SOLIDWORKS 2024 one-edit witnesses (annladder050-r2 step 4, runs\\ann-witness-01: W00 plain resave
against W03 detail letter A->C, W04 section letter B->D, W05 Drawing View1 -> Drawing View9, W06 -> Front Plate
View). Everything else SOLIDWORKS changed in those saves is time stamps and counters that also change in a
plain resave.

View name (any length): every counted string equal to the name in Contents/Definition and Header2, the
"<component>@<name>" strings in Contents/VBLists, Name="<name>" in swXmlContents/KeyWords and "@<name>@" in the
view list of docProps/ISolidWorksInformation.xml. A counted string that changes length shifts nothing else
(no offsets point across it; W06 is the proof: +12 bytes in Definition, +6 in VBLists and Header2).

Label letter (one letter to one letter): the letter's counted strings in Definition (the view record, the
detail circle / section line label, and the label note, "B-B" for a section), the label glyph records (the
letter's character code) and the label text widths: the letter's own width, every running position after it
and the line width, all float32, measured with the note font advances (textedit.ADVANCES).
The detail view record also keeps the letter's x on the sheet, shifted by the width change (measured on one
letter pair, A -> C, in two drawings).
"""

import re
import struct

from . import textedit

DEFINITION = "Contents/Definition"
HEADER = "Header2"
VBLISTS = "Contents/VBLists"
KEYWORDS = "swXmlContents/KeyWords"
INFO = "docProps/ISolidWorksInformation.xml"


DETAIL_X_PER_UNIT = 0.000259811320754727 / 70   # W03: A (710) -> C (780) moved it 0.000259811320754727 m


class LabelRefused(ValueError):
    pass


def _require(ok, why):
    if not ok:
        raise LabelRefused(why)


def cstring(text):
    b = text.encode("utf-16le")
    _require(len(text) < 255, "Name too long (254 characters at most)")
    return b"\xff\xfe\xff" + bytes([len(text)]) + b


def rename_view(streams, old, new):
    """{stream: new bytes} for a view renamed old -> new."""
    _require(new and new == new.strip(), "Give the view a name without leading or trailing spaces")
    _require("@" not in new and "<" not in new and '"' not in new and "&" not in new,
             "View names cannot hold @ < & or quotes")
    out = {}
    d = streams[DEFINITION]
    n = d.count(cstring(old))
    _require(n >= 1, "View %r: its name was not found in the drawing" % old)
    _require(d.count(cstring(new)) == 0, "A view or feature named %r already exists" % new)
    out[DEFINITION] = d.replace(cstring(old), cstring(new))
    if streams.get(HEADER):
        out[HEADER] = streams[HEADER].replace(cstring(old), cstring(new))
    if streams.get(VBLISTS):
        v = streams[VBLISTS]

        def sub(m):
            n = m.group(1)[0]
            raw = m.group(2)[:2 * n]
            try:
                text = raw.decode("utf-16le")
            except UnicodeDecodeError:
                return m.group(0)
            if text.endswith("@" + old):
                return cstring(text[:-len(old)] + new) + m.group(2)[2 * n:]
            return m.group(0)
        out[VBLISTS] = re.sub(rb"\xff\xfe\xff(.)((?:[^\xff]|\xff(?!\xfe\xff))*)",
                              lambda m: sub(m), v, flags=re.S) if b"@\x00" in v else v
    if streams.get(KEYWORDS):
        k = streams[KEYWORDS]
        esc = lambda s: s.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")
        out[KEYWORDS] = k.replace(('Name="%s"' % esc(old)).encode("utf-8"), ('Name="%s"' % esc(new)).encode("utf-8"))
    if streams.get(INFO):
        out[INFO] = streams[INFO].replace(("@%s@" % old).encode("utf-8"), ("@%s@" % new).encode("utf-8"))
    return {k: v for k, v in out.items() if v != streams.get(k)}


def _f32(v):
    return struct.unpack("<f", struct.pack("<f", v))[0]


def _label_texts(old, new):
    """(old text, new text) of every label text that holds the letter: the letter, the section name "B-B", and
    the view label lines "DETAIL A" / "SECTION B-B" (only the label letter changes, not an A inside DETAIL)."""
    return [(old, new), ("%s-%s" % (old, old), "%s-%s" % (new, new)), ("DETAIL " + old, "DETAIL " + new),
            ("SECTION %s-%s" % (old, old), "SECTION %s-%s" % (new, new))]


def _glyphs(d, start, text, limit=1500):
    """Offsets of the character codes of the first glyph array after ``start`` that spells ``text``: one 40-byte
    record per character (width f32 at -24, running position f32 at -6, then 00 00, the character, a reference,
    u32 index, u32 index), the last character bare (followed by 00 00). None if not found."""
    first = struct.pack("<H", ord(text[0]))
    for c in range(start, min(len(d) - 12, start + limit)):
        if d[c:c + 2] != first or d[c - 2:c] != b"\0\0":
            continue
        at = [c + 40 * i for i in range(len(text))]
        ok = True
        for i, (p, ch) in enumerate(zip(at, text)):
            if d[p:p + 2] != struct.pack("<H", ord(ch)) or d[p - 2:p] != b"\0\0":
                ok = False
                break
            last = i == len(text) - 1
            if last:   # the last character is bare; for a one-letter text it must not end another text
                ok = d[p + 2:p + 4] == b"\0\0" and (i > 0 or not (d[p - 37] & 0x80 and d[p - 40:p - 38] != b"\0\0"))
            else:
                ok = bool(d[p + 3] & 0x80) and struct.unpack_from("<I", d, p + 4)[0] == i + 1
            if not ok:
                break
        if ok:
            return at
    return None


# where a label letter is stored, per view kind (W03 / W04 on two drawings each): counted strings of the letter
# alone and of "X-X"
EXPECTED = {"detail": (3, 0), "section": (1, 2)}


def change_letter(streams, old, new, kind=None):
    """{stream: new bytes} for a detail / section label letter old -> new (one capital letter each). ``kind``
    ("detail" or "section") checks that the letter is stored only where that label keeps it; when it is also
    used elsewhere (a datum A, a revision A...) the edit is refused rather than guessed."""
    _require(len(old) == 1 and len(new) == 1 and old.isalpha() and new.isalpha() and old.isupper() and new.isupper(),
             "Label letters are one capital letter")
    _require(old in textedit.ADVANCES and new in textedit.ADVANCES, "Letter outside the measured font")
    src = streams[DEFINITION]
    counts = (src.count(cstring(old)), src.count(cstring("%s-%s" % (old, old))))
    if kind in EXPECTED:
        _require(counts == EXPECTED[kind], "Label %s: the letter is also used elsewhere in the drawing, so it is not "
                 "changed automatically" % old)
    _require(src.count(cstring(new)) == 0 and src.count(cstring("%s-%s" % (new, new))) == 0,
             "Label %s is already used in this drawing" % new)
    d = bytearray(src)
    tokens = []
    for t in (old, "%s-%s" % (old, old)):
        tokens += [(m.start(), t) for m in re.finditer(re.escape(cstring(t)), src)]
    _require(tokens, "Label %s: not found in the drawing" % old)
    A = textedit.ADVANCES
    done = 0
    totals = {}
    for at, t in tokens:
        g = _glyphs(src, at + len(cstring(t)), t)
        if g is None:
            # the detail view record's own copy of the letter is followed by the letter's x on the sheet;
            # SOLIDWORKS shifts it by DETAIL_X_PER_UNIT per font unit of width change (W03, two drawings, same
            # shift to 1e-17 m). A section view record has zeros there.
            e = at + len(cstring(t))
            x = struct.unpack_from("<d", src, e)[0] if e + 8 <= len(src) else 0.0
            if len(t) == 1 and 0.001 < x < 3:
                struct.pack_into("<d", d, e, x + (A[new] - A[old]) * DETAIL_X_PER_UNIT)
            continue
        nt = t.replace(old, new)
        w0 = struct.unpack_from("<f", src, g[0] - 24)[0]
        k = w0 / A[t[0]]
        nice = float("%.4g" % (k * 720)) / 720
        if _f32(A[t[0]] * nice) == w0:
            k = nice
        _require(all(abs(struct.unpack_from("<f", src, p - 24)[0] - _f32(A[ch] * k)) <= 3e-8 for p, ch in zip(g, t)),
                 "Label %s: its glyph widths are not the measured font" % old)
        run = 0
        for p, ch in zip(g, nt):
            struct.pack_into("<H", d, p, ord(ch))
            struct.pack_into("<f", d, p - 24, _f32(A[ch] * k))
            struct.pack_into("<f", d, p - 6, _f32(run * k))
            run += A[ch]
        done += 1
        # line widths that hold this text: the text alone and the view label line around it
        for text, newt in _label_texts(old, new):
            if t in text:
                o = sum(A[c] for c in text) * k
                n = 0.0
                for c in newt:   # SOLIDWORKS adds the float32 widths in float32 (matches all 6 witness totals)
                    n = _f32(n + _f32(A[c] * k))
                totals.setdefault(round(o, 12), (o, n))
    _require(done, "Label %s: its text was not found in the drawing" % old)
    # line totals: float32 near the label texts equal to a whole line's width (within one rounding)
    lo = max(0, min(a for a, _ in tokens) - 1500)
    hi = min(len(d) - 4, max(a for a, _ in tokens) + 1500)
    for i in range(lo, hi):
        f = struct.unpack_from("<f", src, i)[0]
        if not 1e-4 < f < 1:
            continue
        c = i + 24   # the width slot of a glyph record of some other text (e.g. the A of DETAIL): not a total
        if src[c - 2:c] == b"\0\0" and 0x20 <= struct.unpack_from("<H", src, c)[0] < 0x7f and src[c + 3] & 0x80 \
                and 0 < struct.unpack_from("<I", src, c + 4)[0] < 1000:
            continue
        for o, n in totals.values():
            if abs(f - o) <= 3e-8 and bytes(d[i:i + 4]) == src[i:i + 4]:
                struct.pack_into("<f", d, i, n)
    out = bytes(d)
    for t in (old, "%s-%s" % (old, old)):
        out = out.replace(cstring(t), cstring(t.replace(old, new)))
    result = {DEFINITION: out}
    if streams.get(INFO):
        info = streams[INFO]
        i2 = re.sub(rb"@Detail View " + old.encode() + rb" \(", b"@Detail View " + new.encode() + b" (", info)
        i2 = i2.replace(("@Section View %s-%s@" % (old, old)).encode(), ("@Section View %s-%s@" % (new, new)).encode())
        if i2 != info:
            result[INFO] = i2
    if streams.get(KEYWORDS):
        # the search index names default-named label views after their letter (SOLIDWORKS updates it, W03/W04)
        kw = streams[KEYWORDS]
        k2 = re.sub(rb'Name="Detail View ' + old.encode() + rb' \(', b'Name="Detail View ' + new.encode() + b' (', kw)
        k2 = k2.replace(('Name="Section View %s-%s"' % (old, old)).encode(),
                        ('Name="Section View %s-%s"' % (new, new)).encode())
        if k2 != kw:
            result[KEYWORDS] = k2
    return result
