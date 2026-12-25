# SPDX-License-Identifier: LGPL-2.1-or-later
"""What an annotation takes up on the sheet: its text, frame and symbol, without its leader. Tools > Align goes by it.

A symbol's svg can't tell: its square reaches as far as the leader does, to all sides. So the leader's lines are taken out of the
svg, from its tip on, and the rest is drawn once into a small picture. A line of text counts with its whole height, whatever
letters are in it, so that texts put in line stand on one line."""
import math
import re
import xml.etree.ElementTree as ET

import FreeCAD as App

from . import symbolbox

NEAR = 0.02             # mm: two ends of lines are one point
_SEEN = {}              # (svg, leader's tip) -> box round the symbol's middle
_DRAWN = {}             # svg -> its small picture, for on()
LINES = ("AreaHatch", "AutoHatch", "MagneticLine", "Block", "MultiJogLeader", "SectionLine", "ZoneLines")   # their lines count, not the room between
_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def _tag(e):
    return e.tag.rsplit("}", 1)[-1] if isinstance(e.tag, str) else ""


def _numbers(text):
    return [float(v) for v in re.findall(r"-?\d+(?:\.\d*)?(?:[eE][-+]?\d+)?", text or "")]


def _meet(p, q):
    return abs(p[0] - q[0]) <= NEAR and abs(p[1] - q[1]) <= NEAR


def _leader(root, tip, stops):
    """The parts of the svg that make up the leader ending at tip: arrow, lines and bends. stops(p): the leader ends there,
    what goes on is the symbol's own (a weld symbol's reference line)."""
    out, ends = [], [tip]
    rest = [e for e in root if _tag(e) in ("line", "polygon", "circle", "path")]
    for e in list(rest):                                            # the arrow, dot or triangle round the tip, a curved leader
        n, at = _numbers(e.get("points") or e.get("d")), False
        if _tag(e) == "polygon" and len(n) == 6:
            at = all(math.dist(tip, n[i:i + 2]) < 4 for i in (0, 2, 4)) and (
                any(_meet(tip, n[i:i + 2]) for i in (0, 2, 4)) or _meet(tip, ((n[0] + n[2]) / 2, (n[1] + n[3]) / 2)))
        elif _tag(e) == "circle":
            at = float(e.get("r", 9)) < 1 and _meet(tip, (float(e.get("cx", 0)), float(e.get("cy", 0))))
        elif _tag(e) == "path":
            at = len(n) >= 4 and _meet(tip, n[-2:])
        if at:
            out.append(e)
            rest.remove(e)
    while ends:
        p = ends.pop()
        for e in [e for e in rest if _tag(e) == "line"]:
            a, b = ((float(e.get("x" + k, 0)), float(e.get("y" + k, 0))) for k in "12")
            if _meet(p, a) or _meet(p, b):
                out.append(e)
                rest.remove(e)
                q = b if _meet(p, a) else a
                if not stops(q):
                    ends.append(q)
    return out


def _picture(svg, fine=10.0, most=2400.0):
    """(rows of a small picture of what an svg draws, its left and top in the svg's mm, dots per mm); None: no svg."""
    from PySide import QtCore, QtGui, QtSvg
    r = QtSvg.QSvgRenderer(QtCore.QByteArray(svg if isinstance(svg, bytes) else svg.encode("utf-8")))
    box = r.viewBoxF()
    if not r.isValid() or box.isEmpty():
        return None
    m = 10.0                                    # (a long text can stand out of the svg's own box; the sheet shows it all the same)
    x0, y0, wide, high = box.x() - m, box.y() - m, box.width() + 2 * m, box.height() + 2 * m
    k = min(fine, most / max(wide, high))
    im = QtGui.QImage(math.ceil(wide * k), math.ceil(high * k), QtGui.QImage.Format_Alpha8)
    im.fill(0)
    p = QtGui.QPainter(im)
    try:
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        r.render(p, QtCore.QRectF(m * k, m * k, box.width() * k, box.height() * k))
    finally:
        p.end()
    w, h, n = im.width(), im.height(), im.bytesPerLine()
    data = bytes(im.constBits())
    return [data[y * n:y * n + w] for y in range(h)], x0, y0, k


def _ink(svg):
    """(left, top, right, bottom) of what an svg draws, in its own mm; None: nothing."""
    drawn = _picture(svg)
    if drawn is None:
        return None
    rows, x0, y0, k = drawn
    w = len(rows[0])
    used = [y for y, row in enumerate(rows) if max(row) > 100]
    if not used:
        return None
    left = min(next(x for x, v in enumerate(rows[y]) if v > 100) for y in used)
    right = max(w - next(x for x, v in enumerate(reversed(rows[y])) if v > 100) for y in used)
    return x0 + left / k, y0 + used[0] / k, x0 + right / k, y0 + (used[-1] + 1) / k


def _written(root):
    """The svg text of an element tree, its letters at their very size."""
    text = ET.tostring(root, encoding="unicode")
    return symbolbox.letters(text.replace("<ns0:", "<").replace("</ns0:", "</").replace("xmlns:ns0=", "xmlns="))


def _box(svg, tip, kind=""):
    """The box of what svg draws without the leader that ends at tip (its own mm, y down)."""
    root = ET.fromstring(symbolbox.plain(svg))
    if tip is not None:
        own, k = root, re.fullmatch(r"scale\(([\d.]+)\)", root[0].get("transform", "")) if len(root) == 1 else None
        if k:                                                       # a weld symbol at the scale of Document Properties
            own, tip = root[0], (tip[0] / float(k.group(1)), tip[1] / float(k.group(1)))
        if kind == "DatumTarget":                                   # behind its texts: the leader and the target on the part
            n = max([i for i, e in enumerate(own) if _tag(e) == "text"] or [-1])
            gone = list(own)[n + 1:]
        else:
            gone = _leader(own, tip, (lambda p: abs(p[1]) <= NEAR) if kind == "WeldSymbol" else (lambda p: False))
        for e in gone:
            own.remove(e)
    ink = _ink(_written(root))
    if ink is None:
        return None
    texts = [e for e in root if _tag(e) == "text"]
    if texts and len(texts) == sum(1 for e in root.iter() if _tag(e) == "text"):      # (none is turned)
        for e in texts:
            root.remove(e)
        rest = _ink(_written(root))
        size = [(float(e.get("y", 0)), float(e.get("font-size", 3.5))) for e in texts]
        top, low = min(y - 1.1 * s for y, s in size), max(y + 0.3 * s for y, s in size)
        if rest is not None:
            top, low = min(top, rest[1]), max(low, rest[3])
        ink = ink[0], top, ink[2], low
    return ink


def tip_of(o):
    """Where the symbol's leader ends (sheet mm), or None."""
    t = getattr(o, "SWTip", None)
    if t is not None:
        return (t.x, t.y) if t.z >= 0 else None
    from . import drawannot as DA, drawsymleader
    if "SWBalloonTip" in o.PropertiesList:
        return DA.balloon_tip(o)
    return drawsymleader.tip(o)


def place(o):
    """The object's middle on the sheet; a dimension's own X, Y go by its view."""
    from . import drawmenu
    return drawmenu._place(o)


def shift(o, dx, dy):
    for prop, by in (("X", dx), ("Y", dy)):
        if abs(by) > 1e-9:
            setattr(o, prop, float(getattr(o, prop)) + by)


def of(o):
    """(left, bottom, right, top) on the sheet, mm, of an annotation or a dimension's text."""
    x, y = place(o)
    if o.TypeId == "TechDraw::DrawViewDimension":
        from . import drawdimlines
        w, h = drawdimlines.text_box(o)
        return x - w, y - h, x + w, y + h
    if o.TypeId != "TechDraw::DrawViewSymbol":
        return x, y, x, y
    k, turn = float(getattr(o, "Scale", 1) or 1), math.radians(float(getattr(o, "Rotation", 0) or 0))
    try:
        tip = tip_of(o)
        if tip is not None:
            tip = round((tip[0] - x) / k, 4), round((y - tip[1]) / k, 4)
        kind = getattr(o, "SWAnnotation", "")
        if tip is None and kind == "WeldSymbol":
            tip = -12.0, 8.0                                        # (WeldSymbolPanel.place draws one there)
        key = (o.Symbol, tip)
        if key not in _SEEN:
            while len(_SEEN) > 200:
                _SEEN.pop(next(iter(_SEEN)))
            _SEEN[key] = _box(o.Symbol, tip, kind)
        box = _SEEN[key]
    except Exception as error:
        _fw_log("annobox.py:of", error)
        box = None
    if box is None:
        return x, y, x, y
    c, s = math.cos(turn), math.sin(turn)
    pts = [(k * (px * c + py * s), k * (px * s - py * c)) for px in (box[0], box[2]) for py in (box[1], box[3])]
    return x + min(p[0] for p in pts), y + min(p[1] for p in pts), x + max(p[0] for p in pts), y + max(p[1] for p in pts)


def on(o, x, y, near):
    """True when the sheet's point (x, y) is on what the annotation draws, within near mm, or in its text or frame. Its square
    reaches as far as its leader does, to all sides, over views and other symbols."""
    if o.TypeId != "TechDraw::DrawViewSymbol":
        return True
    try:
        x0, y0 = place(o)
        k, turn = float(getattr(o, "Scale", 1) or 1), math.radians(float(getattr(o, "Rotation", 0) or 0))
        if o.Symbol not in _DRAWN:
            while len(_DRAWN) > 60:
                _DRAWN.pop(next(iter(_DRAWN)))
            _DRAWN[o.Symbol] = _picture(o.Symbol, 4.0, 1000.0)
        drawn = _DRAWN[o.Symbol]
        if drawn is None:
            return True
        rows, left, top, dots = drawn
        dx, dy, c, s = (x - x0) / k, (y - y0) / k, math.cos(turn), math.sin(turn)
        px, py = ((dx * c + dy * s) - left) * dots, ((dx * s - dy * c) - top) * dots
        r = near / k * dots
        for j in range(max(0, math.floor(py - r)), min(len(rows), math.ceil(py + r))):
            wide = math.sqrt(max(0.0, r * r - (j + 0.5 - py) ** 2))
            part = rows[j][max(0, math.floor(px - wide)):max(0, math.ceil(px + wide))]
            if part and max(part) > 12:
                return True
        if getattr(o, "SWAnnotation", "") in LINES:
            return False
        box = of(o)
        return box[0] <= x <= box[2] and box[1] <= y <= box[3]
    except Exception as error:
        _fw_log("annobox.py:on", error)
        return True
