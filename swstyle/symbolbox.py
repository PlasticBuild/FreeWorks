# SPDX-License-Identifier: LGPL-2.1-or-later
"""A sheet symbol is drawn as large as it says, and so are its letters.

FreeCAD 26.3 takes a symbol's size from its svg's viewBox in whole mm and stretches the picture to that: a note 20.4 mm wide is
drawn 20 mm wide, one of 21.4 mm 22 mm wide. So its text is up to 5 % too small or too large and the tip of its leader stands
beside the point it was given. With corners at whole mm it is right. (The width and height of the svg make no difference.)

Qt drops the decimals of a font-size: letters of 3.5 mm are drawn at 3 mm, of 2.5 at 2, and those of less than 2 mm not at
all. It also puts the middle of a text to whole units, up to half a mm beside the middle of its balloon, and in a PDF it draws bold
letters of a font without them twice, 1 mm apart. So a text is written ten times as large and stands in a group that scales it
down round its place.

And Qt takes a list of fonts, "osifont, Arial", for the name of one font: there is none, and the text comes in the font of the
windows, wider than the drawing's. So a text names the first font of its list that this computer has; the list stays with it."""
import html
import math
import re

from PySide import QtCore, QtGui

_HEAD = re.compile(r'width="([\d.eE+-]+)mm" height="([\d.eE+-]+)mm" viewBox="([\d.eE+-]+) ([\d.eE+-]+) ([\d.eE+-]+) ([\d.eE+-]+)"')


_TEXT = re.compile(r"<text\b([^>]*)>(.*?)</text>", re.S)
_SIZE = re.compile(r'\bfont-size="([\d.]+)"')
_FONTS = re.compile(r'font-family="([^"]*)"(?: data-fonts="([^"]*)")?')
_SIZED = re.compile(r'<g data-size="([\d.]+)" transform="[^"]*">(<text\b.*?</text>)</g>', re.S)


def _place(attributes, name):
    m = re.search(r'(?:^|\s)%s="([-+\d.eE]+)"' % name, attributes)
    return float(m.group(1)) if m else 0.0


def _installed(names):
    """The first of a list of fonts that this computer has. (osifont comes with FreeCAD's drawings, when they are loaded.)"""
    names = [n.strip().strip("'") for n in names.split(",") if n.strip()]
    return next((n for n in names if n == "osifont" or QtGui.QFontDatabase.hasFamily(html.unescape(n))), names[0] if names else "osifont")


def one_font(svg):
    """svg with each list of fonts as the one that is drawn, the list in data-fonts beside it."""
    def one(m):
        names = m.group(2) or m.group(1)
        return 'font-family="%s" data-fonts="%s"' % (_installed(names), names) if "," in names else m.group(0)
    return _FONTS.sub(one, svg) if svg and "font-family" in svg else svg


def font_lists(svg):
    """svg with its lists of fonts as they were written (one_font() taken back)."""
    return _FONTS.sub(lambda m: 'font-family="%s"' % (m.group(2) or m.group(1)), svg or "")


_METRICS = {}
# Qt 6.12 (FreeCAD 27.1) measures each letter in whole pixels unless told not to; it still draws them as wide as before.
_WHOLE_PIXELS = tuple(int(n) for n in re.findall(r"\d+", QtCore.qVersion())[:2]) >= (6, 12)


def text_width(text, size, names, look=""):
    """How wide a line of letters size mm high is drawn in the first font of names that is here, mm. look: the svg's bold
    and italic (Qt's svg has no letter spacing). None where nothing can be measured (no window, or a font still to come)."""
    name = html.unescape(_installed(names))
    if size <= 0 or not isinstance(QtCore.QCoreApplication.instance(), QtGui.QGuiApplication) or not QtGui.QFontDatabase.hasFamily(name):
        return None
    big = max(1, math.ceil(size)) if "letter-spacing" in look else max(10, math.ceil(size * 10 - 1e-6))      # as letters() draws it
    key = (name, big, "bold" in look, "italic" in look)
    if key not in _METRICS:
        font = QtGui.QFont(name)
        font.setPixelSize(big)
        font.setBold(key[2])
        font.setItalic(key[3])
        if _WHOLE_PIXELS:
            font.setHintingPreference(QtGui.QFont.HintingPreference.PreferNoHinting)
        _METRICS[key] = QtGui.QFontMetricsF(font)
    return _METRICS[key].horizontalAdvance(text) * size / big


_ITS_OWN = re.compile(r"\s(?:transform|letter-spacing)=")      # what a text ten times as large would have to change as well


def letters(svg):
    """svg with each text in a group that draws it at its very size and place, in the font it is for."""
    def one(m):
        size = _SIZE.search(m.group(1))
        if size is None or size.group(1) == "." or "font-size" in m.group(2):
            return m.group(0)
        mm = float(size.group(1))
        if mm <= 0:
            return m.group(0)
        if _ITS_OWN.search(m.group(1)) or " x=" in m.group(2) or " y=" in m.group(2):
            if mm > 1.5 and abs(mm - round(mm)) < 1e-6:
                return m.group(0)
            big = math.ceil(mm) if mm > 1 else 10
        else:
            big = max(10, math.ceil(mm * 10 - 1e-6))
        k = mm / big
        x, y = _place(m.group(1), "x"), _place(m.group(1), "y")
        return '<g data-size="%s" transform="translate(%.6g %.6g) scale(%.6g)">%s</g>' % (
            size.group(1), x * (1 - k), y * (1 - k), k,
            m.group(0).replace(size.group(0), 'font-size="%d"' % big, 1))
    return one_font(_TEXT.sub(one, plain(svg))) if svg and "<text" in svg else svg


def plain(svg):
    """svg with its texts as they were written, each with its own size and fonts (letters() taken back)."""
    return font_lists(_SIZED.sub(lambda m: _SIZE.sub('font-size="%s"' % m.group(1), m.group(2), 1), svg or ""))


def _off(mm):
    return abs(mm - round(mm)) > 1e-4


def whole(svg):
    """svg with its corners at whole mm, or as near to that as its middle allows, and its letters at their very size; the
    picture itself stays as it is, round the same middle. Unchanged when it is so already, or when its unit is not the mm
    (a picture from elsewhere)."""
    m = _HEAD.search(svg or "")
    if m is None:
        return svg
    try:
        w, h, x, y, vw, vh = (float(v) for v in m.groups())
    except ValueError:
        return svg
    if abs(w - vw) > 1e-3 or abs(h - vh) > 1e-3 or w <= 0 or h <= 0:
        return svg
    if _off(w) or _off(x):                          # (an even side: the corners of a picture round 0 are whole then)
        x, w = x + w / 2, 2 * math.ceil(w / 2 - 1e-4)
        x -= w / 2
    if _off(h) or _off(y):
        y, h = y + h / 2, 2 * math.ceil(h / 2 - 1e-4)
        y -= h / 2
    if (w, h) != (vw, vh):
        svg = '%swidth="%gmm" height="%gmm" viewBox="%.6g %.6g %g %g"%s' % (
            svg[:m.start()], w, h, round(x, 3) + 0.0, round(y, 3) + 0.0, w, h, svg[m.end():])
    return letters(svg)


def square(body, R):
    """A symbol's svg: body in a square of 2 R round its middle."""
    return whole('<svg xmlns="http://www.w3.org/2000/svg" width="%gmm" height="%gmm" viewBox="%g %g %g %g">%s</svg>'
                 % (2 * R, 2 * R, -R, -R, 2 * R, 2 * R, body))
