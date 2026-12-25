# SPDX-License-Identifier: LGPL-2.1-or-later
"""A drawing's own sheet format (border, title block and their texts) as the page's TechDraw template.

TechDraw takes a page's size, border and title block from an SVG file. The stock blank templates know only the common
paper sizes and hold no title block, so each sheet of an opened drawing gets a template of its own: the sheet's exact
size, the lines of its sheet format, and its texts with the values SOLIDWORKS last showed, and what is drawn on the sheet itself. FreeCAD keeps a copy of the
template in the document. The texts are not editable fields: a title block edit can not be written to the drawing yet.
"""
import math
import os
import re
import tempfile
import zlib
from xml.sax.saxutils import escape, quoteattr

LINE_GREY = (192, 192, 192)         # SOLIDWORKS's own colour of a sheet format's lines (in its PDFs too)
FONT = "Century Gothic"
DASHES = {1: "2,1", 2: "6,1,1,1,1,1", 3: "6,1,1,1", 4: "8,1.5,1.5,1.5", 5: "0.6,0.6"}      # mm, by line style
ANCHOR = {0: "start", 1: "middle", 2: "end"}
NOT_XML = re.compile("[\x00-\x08\x0b-\x1f\ufffe\uffff]")      # one of these and the whole template is not read


def _rgb(colour):
    return "#%02x%02x%02x" % tuple(colour)


def _stretch(text, font, em, width):
    """How much wider the text must be drawn to be as wide as in SOLIDWORKS: 1.0 with the drawing's own font. Without that
    font (SOLIDWORKS installs it) another one takes its place, and a wider one would run over the title block's lines."""
    try:
        import FreeCAD as App
        if not App.GuiUp or width <= 0:
            return 1.0
        from PySide import QtGui
        f = QtGui.QFont(font)
        f.setPixelSize(1000)
        now = QtGui.QFontMetricsF(f).horizontalAdvance(text) / 1000 * em
    except Exception:
        return 1.0
    k = width / now if now > 0 else 1.0
    return k if abs(k - 1) > .03 and .4 < k < 2.5 else 1.0


def _text(x, y, just, em, font, colour, text, k=1.0):
    """One line of text on its base line. (Qt cuts a font size to a whole number: the text is written 100 times as large and
    drawn at 1/100.)"""
    return ('<text transform="translate(%.4f %.4f) scale(%.6f .01)" font-family=%s font-size="%d" '
            'text-anchor="%s" fill="%s" xml:space="preserve">%s</text>'
            % (x, y, k / 100, quoteattr(font), round(em * 100), ANCHOR.get(just, "start"), _rgb(colour), escape(text)))


def _line(p, q, width, colour, style, h):
    dash = 'stroke-linecap="square"' if style not in DASHES else 'stroke-dasharray="%s"' % DASHES[style]
    return ('<line x1="%.4f" y1="%.4f" x2="%.4f" y2="%.4f" stroke="%s" stroke-width="%.3f" %s/>'
            % (p[0] * 1000, h - p[1] * 1000, q[0] * 1000, h - q[1] * 1000, _rgb(colour or LINE_GREY), width, dash))


def _arc(c, r, span, width, colour, style, h):
    x, y, r = c[0] * 1000, h - c[1] * 1000, r * 1000
    look = 'fill="none" stroke="%s" stroke-width="%.3f"' % (_rgb(colour or LINE_GREY), width)
    if style in DASHES:
        look += ' stroke-dasharray="%s"' % DASHES[style]
    if span is None:
        return '<circle cx="%.4f" cy="%.4f" r="%.4f" %s/>' % (x, y, r, look)
    a, b = (math.radians(s) for s in span)
    return '<path d="M %.4f %.4f A %.4f %.4f 0 %d 0 %.4f %.4f" %s/>' % (
        x + r * math.cos(a), y - r * math.sin(a), r, r, b - a > math.pi, x + r * math.cos(b), y - r * math.sin(b), look)


STROKE = {"SWTXT": .56, "SWROMNS": .56}     # how wide a letter of AutoCAD's own fonts is, in font heights (measured on notes)
CAPITAL, STEP = .75, .96                    # a capital's height, and from line to line, in font heights


def _drawn(art, h):
    """What is drawn on the sheet itself (sheetart)."""
    out = [_line(*ln, h) for ln in art["lines"]] + [_arc(*a, h) for a in art["arcs"]]
    for pts, colour in art["solids"]:
        out.append('<polygon points="%s" fill="%s"/>' % (" ".join("%.4f,%.4f" % (x * 1000, h - y * 1000) for x, y in pts),
                                                         _rgb(colour)))
    for t in art["texts"]:
        em, font, (x, y) = t["em"] * 1000, t["font"] or FONT, t["at"]
        letter = STROKE.get(font, .56) * em
        wide = [len(s) * letter for s in (t["text"], max(t["over"], t["under"], key=len))]
        left, base = x * 1000 - sum(wide) / 2, h - y * 1000 + CAPITAL * em
        two = STEP * em if wide[1] else 0.0
        for text, at, down in ((t["text"], left, two / 2), (t["over"], left + wide[0], 0.0), (t["under"], left + wide[0], two)):
            text = NOT_XML.sub(" ", text)
            if text.strip():
                out.append(_text(at, base + down, 0, em, font, t["colour"], text, _stretch(text, font, em, len(text) * letter)))
    return out


def svg(size, fmt, art=None):
    """The template of a sheet ``size`` (width, height in metres) with its format's lines and notes (walked.read), and what
    is drawn on the sheet itself (sheetart)."""
    w, h = size[0] * 1000, size[1] * 1000
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<svg xmlns="http://www.w3.org/2000/svg" version="1.1" width="%.4gmm" height="%.4gmm" viewBox="0 0 %.4g %.4g">'
           % (w, h, w, h)]
    for (x0, y0), (x1, y1), width, colour, style in (fmt or {}).get("lines", ()):
        out.append(_line((x0, y0), (x1, y1), width, colour, style, h))
    for n in (fmt or {}).get("notes", ()):
        (x, y), em, font = n["position"], n["em"], n["font"] or FONT
        top = y
        for line, (width, height, ascent, _letters) in zip(n["lines"], n["boxes"]):
            base, top = top - ascent, top - height
            line = NOT_XML.sub(" ", line)
            if not line.strip() or not em:
                continue
            k = _stretch(line, font, em * 1000, width * 1000)
            out.append(_text(x * 1000, h - base * 1000, n["just"], em * 1000, font, n["colour"] or (0, 0, 0), line, k))
    if art:
        drawn = _drawn(art, h)
        if drawn:                   # marked, so that another sheet format can take it over (carried)
            out += ['<g id="sheet-art" data-h="%.4f">' % h] + drawn + ['</g>']
    out.append("</svg>\n")
    return "\n".join(out)


ART = re.compile(r'<g id="sheet-art" data-h="([0-9.]+)">\n.*?\n</g>', re.S)


def carried(old, path, folder):
    """The sheet format file ``path`` with what was drawn on the sheet itself taken over from ``old`` (the text of the
    sheet's template now), written under ``folder`` with the same file name; ``path`` itself when nothing was drawn.

    What is drawn on a sheet is not part of its sheet format: in SOLIDWORKS it stays when the format is hidden or changed.
    It keeps its place from the sheet's lower left corner."""
    art = ART.search(old or "")
    if not art:
        return path
    with open(path, encoding="utf-8-sig") as fh:
        new = fh.read()
    if ART.search(new):             # a saved format that brings drawn lines of its own
        return path
    root = re.search(r"<svg\b[^>]*>", new, re.S)
    end = new.rfind("</svg>")
    if not root or end < 0:
        return path
    tall = re.search(r'\sheight\s*=\s*["\']([0-9.]+)\s*(?:mm)?["\']', root.group(0))
    box = re.search(r'\sviewBox\s*=\s*["\']([-0-9.eE, ]+)["\']', root.group(0))
    if not tall:
        return path
    tall = float(tall.group(1))
    x, y, _w, units = (float(v) for v in box.group(1).replace(",", " ").split()) if box else (0, 0, 0, tall)
    k = units / tall                # units of the new file in a millimetre
    group = '<g transform="translate(%.6f %.6f) scale(%.8f)">\n%s\n</g>\n' % (
        x, y + (tall - float(art.group(1))) * k, k, art.group(0))
    text = new[:end] + group + new[end:]
    into = os.path.join(folder, "%08x" % zlib.crc32(text.encode("utf-8")))
    os.makedirs(into, exist_ok=True)
    out = os.path.join(into, os.path.basename(path))
    with open(out, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    return out


def alone(path, folder):
    """The sheet format of a sheet whose file ``path`` carried() wrote under ``folder``, for another sheet: without what is
    drawn on the first one. Any other ``path`` as it is."""
    if not os.path.abspath(path).startswith(os.path.abspath(folder) + os.sep) or not os.path.isfile(path):
        return path
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    text = re.sub(r'<g transform="[^"]*">\n' + ART.pattern + r"\n</g>\n", "", text, flags=re.S)
    into = os.path.join(folder, "%08x" % zlib.crc32(text.encode("utf-8")))
    os.makedirs(into, exist_ok=True)
    out = os.path.join(into, os.path.basename(path))
    with open(out, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    return out


def template(size, fmt, art=None):
    """A file with the sheet's template. The caller deletes it (``discard``) once the page has taken it over."""
    fd, path = tempfile.mkstemp(prefix="sheet-", suffix=".svg")
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(svg(size, fmt, art))
    return path


def discard(path):
    try:
        os.unlink(path)
    except OSError:
        pass
