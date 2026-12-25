# SPDX-License-Identifier: LGPL-2.1-or-later
"""FreeWorks drawings: what TechDraw's DXF leaves out of a sheet, as DXF entities.

TechDraw writes the views' edges, the dimensions and its own plain annotations. Notes, balloons, surface finish, weld and
tolerance symbols, datums, area hatch, revision clouds, tables, section lines and detail circles were left out without a
message; SOLIDWORKS writes them. Its picture of a dimension has no tolerance and no leader line, and it writes hidden views
and dimensions. Each thing is drawn here, by the item that draws it on the sheet, into an SVG (Qt's SVG generator), and its
lines, circles, filled arrows and texts become LINE, LWPOLYLINE, CIRCLE, SOLID and TEXT entities at the place, size and
turn they have on the sheet."""

import math
import re
import xml.etree.ElementTree as ET

import FreeCAD as App
from PySide import QtCore, QtGui, QtWidgets

from . import drawdxf
from . import drawings as D

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


# TechDraw's item types (its QGIUserTypes, counted from QGraphicsItem::UserType) that belong to a view's frame on screen
FRAME = (0, 3, 4)               # border, label, lock
CAPTION = 12
FLAT = 0.01                     # mm: how far a curve's polyline may be from it
LIGHT, DARK = 235, 170          # lightness: paler is paper, a darker fill is written as filled


# --------------------------------------------------------------------------- what is on the sheet
def _tree(page):
    """Every object of the sheet once, those in projection groups and clips included."""
    seen, todo = set(), list(page.Views or [])
    while todo:
        o = todo.pop(0)
        if o is None or o.Name in seen:
            continue
        seen.add(o.Name)
        yield o
        todo += list(getattr(o, "Views", []) or [])


def left_out(page):
    """The sheet's objects TechDraw's DXF has nothing of (symbols, tables, balloons, leaders), or not at their place
    (annotations)."""
    out = []
    for o in _tree(page):
        if any(o.isDerivedFrom("TechDraw::" + t) for t in
               ("DrawViewPart", "DrawViewDimension", "DrawViewDimExtent", "DrawViewCollection", "DrawViewImage")):
            continue
        if getattr(o, "SWCropMaskOf", ""):          # the paper round a cropped view
            continue
        out.append(o)
    return out


def layers_off(page):
    """The names of the drawing's layers that are off."""
    from . import drawextras
    try:
        return {name for name, _colour, on in drawextras.layers(page) if on == "0"}
    except Exception as _fw_err:
        _fw_log("drawdxfnotes.py:layers", _fw_err)
        return set()


def hidden(page, layers=True):
    """The names of the objects the sheet does not show: hidden ones, what is in a hidden group, and the dimensions and
    balloons of a view that is not shown. layers: not those hidden with their layer, or with that of their projection group.
    They are written on that layer, which is off."""
    from . import drawcrop, drawextras
    off = layers_off(page) if layers else set()
    out, unseen = set(), set()

    def visit(o, dark, gone):
        if o is None or o.Name in unseen:
            return
        vo = getattr(o, "ViewObject", None)
        away = vo is not None and not vo.Visibility
        dark, gone = dark or away, gone or away and drawextras.layer_of(o) not in off
        if dark:
            unseen.add(o.Name)
        if gone:
            out.add(o.Name)
        for ch in list(getattr(o, "Views", []) or []):
            visit(ch, dark, gone)
    for o in list(page.Views or []):
        visit(o, False, False)
    for o in _tree(page):
        v = drawcrop._view_of(o) if o.Name not in out else None
        if v is not None and v.Name in unseen:
            out.add(o.Name)
    for o in page.Views or []:                                          # a hidden crop's profile and jagged outline
        crop = page.Document.getObject(drawcrop.crop_name(o) or "-")
        if crop is not None and not drawcrop._shown(crop):
            out.add(o.Name)
    return out


def marked_views(page):
    """The views that may carry a section line, a detail circle, break lines or centre lines."""
    views = [o for o in _tree(page) if o.isDerivedFrom("TechDraw::DrawViewPart") and not getattr(o, "SWShadeOf", "")]
    out = [getattr(v, "BaseView", None) for v in views]
    for v in views:
        vo = getattr(v, "ViewObject", None)
        if v.isDerivedFrom("TechDraw::DrawBrokenView") or any(getattr(vo, p, False) for p in
                                                              ("HorizCenterLine", "VertCenterLine")):
            out.append(v)
    names = {v.Name for v in out if v is not None}
    return [v for v in views if v.Name in names]


# --------------------------------------------------------------------------- drawing one item as SVG
def _kind(it):
    return it.type() - int(QtWidgets.QGraphicsItem.UserType)


def _parts(it, top=True):
    """it and what is under it, without other objects' items, hidden ones and the frame shown under the mouse."""
    if not it.isVisible() or (not top and it.data(1)) or _kind(it) in FRAME:
        return
    yield it
    for ch in sorted(it.childItems(), key=lambda c: c.zValue()):
        for x in _parts(ch, False):
            yield x


class _Sketch(object):
    """An SVG drawn with a QPainter, in scene units."""

    def __enter__(self):
        try:
            from PySide import QtSvg
        except ImportError:
            from PySide6 import QtSvg
        self.buf = QtCore.QBuffer()
        self.buf.open(QtCore.QIODevice.WriteOnly)
        g = QtSvg.QSvgGenerator()
        g.setOutputDevice(self.buf)
        g.setResolution(72)
        g.setSize(QtCore.QSize(1000, 1000))
        g.setViewBox(QtCore.QRectF(0, 0, 1000, 1000))
        self.gen = g
        self.painter = QtGui.QPainter(g)
        return self

    def __exit__(self, *exc):
        if self.painter.isActive():
            self.painter.end()
        self.buf.close()
        return False

    def text(self):
        self.painter.end()
        return bytes(self.buf.data()).decode("utf-8", "replace")


def _svg_of(items):
    """The SVG the items draw, each at its place in the scene."""
    with _Sketch() as s:
        for it in items:
            s.painter.save()
            s.painter.setTransform(it.sceneTransform(), True)
            opt = QtWidgets.QStyleOptionGraphicsItem()
            opt.exposedRect = it.boundingRect()
            it.paint(s.painter, opt, None)
            s.painter.restore()
        return s.text()


def _symbol(o, it):
    """(SVG, texts) of a symbol or table: its picture without its texts, and those from its own SVG (with the anchor
    they were written with); None when it is not drawn from an SVG."""
    from . import drawpdftext
    svg = str(getattr(o, "Symbol", "") or "")
    child = drawpdftext.RealText._svg_item(it) if svg else None
    if child is None or not child.isVisible():
        return None
    try:
        from PySide import QtSvg
    except ImportError:
        from PySide6 import QtSvg
    import io
    full = QtSvg.QSvgRenderer(QtCore.QByteArray(svg.encode("utf-8")))
    data, texts = drawpdftext.split_svg(io.BytesIO(svg.encode("utf-8")))
    bare = QtSvg.QSvgRenderer(QtCore.QByteArray(data))
    vb, r = full.viewBoxF(), child.boundingRect()
    if not full.isValid() or not bare.isValid() or min(vb.width(), vb.height(), r.width(), r.height()) <= 0:
        return None
    bare.setViewBox(vb)
    t = child.sceneTransform()
    with _Sketch() as s:
        s.painter.setTransform(t, True)
        bare.render(s.painter, r)
        out = s.text()
    kx, ky = r.width() / vb.width(), r.height() / vb.height()
    m = drawdxf._mat((t.m11(), t.m12(), t.m21(), t.m22(), t.dx(), t.dy()),
                     (kx, 0, 0, ky, r.x() - vb.x() * kx, r.y() - vb.y() * ky))
    for w in texts:
        a = math.radians(w.get("angle", 0.0))
        w["m"] = drawdxf._mat(m, (math.cos(a), math.sin(a), -math.sin(a), math.cos(a), w["x"], w["y"]))
    return out, texts


# --------------------------------------------------------------------------- SVG to entities
def _numbers(text):
    return [float(x) for x in re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", text or "")]


def _cubic(p0, p1, p2, p3, tol):
    """The points after p0 of a Bezier curve's polyline, within tol of it."""
    d = max(math.hypot(p0[0] - 2 * p1[0] + p2[0], p0[1] - 2 * p1[1] + p2[1]),
            math.hypot(p1[0] - 2 * p2[0] + p3[0], p1[1] - 2 * p2[1] + p3[1]))
    n = max(1, min(200, int(math.ceil(math.sqrt(0.75 * d / tol)))))
    out = []
    for i in range(1, n + 1):
        t = i / float(n)
        u = 1 - t
        a, b, c, e = u * u * u, 3 * u * u * t, 3 * u * t * t, t * t * t
        out.append((a * p0[0] + b * p1[0] + c * p2[0] + e * p3[0], a * p0[1] + b * p1[1] + c * p2[1] + e * p3[1]))
    return out


def _path(d, tol):
    """[(points, closed)] of a path of Qt's SVG generator (M, L, C and Z, absolute)."""
    out, cur = [], []
    v = []
    for cmd, args in re.findall(r"([MLCZz])([^MLCZz]*)", d or ""):
        v = _numbers(args)
        if cmd == "M":
            if len(cur) > 1:
                out.append(cur)
            cur = [(v[0], v[1])]
            v = v[2:]
            cmd = "L"
        if cmd == "L":
            cur += list(zip(v[::2], v[1::2]))
        elif cmd == "C":
            for i in range(0, len(v) - 5, 6):
                cur += _cubic(cur[-1], (v[i], v[i + 1]), (v[i + 2], v[i + 3]), (v[i + 4], v[i + 5]), tol)
        elif cmd in "Zz" and cur:
            cur.append(cur[0])
            out.append(cur)
            cur = [cur[0]]
    if len(cur) > 1:
        out.append(cur)
    got = []
    for pts in out:
        slim = [pts[0]] + [b for a, b in zip(pts, pts[1:]) if math.hypot(a[0] - b[0], a[1] - b[1]) > tol * 1e-3]
        if len(slim) < 2:
            continue
        closed = len(slim) > 3 and math.hypot(slim[0][0] - slim[-1][0], slim[0][1] - slim[-1][1]) <= tol * 1e-3
        got.append((slim[:-1] if closed else slim, closed))
    return got


def _triangles(pts):
    """A plain outline cut into triangles (ears), [] when it crosses itself."""
    pts = [p for i, p in enumerate(pts) if math.hypot(p[0] - pts[i - 1][0], p[1] - pts[i - 1][1]) > 1e-6]

    def cross(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    if len(pts) < 3 or len(pts) > 400:
        return []
    if sum(a[0] * b[1] - a[1] * b[0] for a, b in zip(pts, pts[1:] + pts[:1])) < 0:
        pts = pts[::-1]
    out = []
    while len(pts) > 3:
        for i in range(len(pts)):
            a, b, c = pts[i - 1], pts[i], pts[(i + 1) % len(pts)]
            k = cross(a, b, c)
            if k < 0 or (k > 0 and any(q not in (a, b, c) and min(cross(a, b, q), cross(b, c, q), cross(c, a, q)) >= 0
                                       for q in pts)):
                continue
            if k > 0:
                out.append((a, b, c))
            del pts[i]
            break
        else:
            return []
    return out + ([tuple(pts)] if cross(*pts) > 0 else [])


def _filled(outlines):
    """The triangles of outlines filled, those inside others as holes; [] when they can not be."""
    import Part
    wires = []
    for pts in outlines:
        pts = [App.Vector(x, y, 0) for x, y in pts]
        pts = [q for i, q in enumerate(pts) if (q - pts[i - 1]).Length > 1e-6]
        if len(pts) > 2 and Part.makePolygon(pts + pts[:1]).BoundBox.DiagonalLength > 1e-4:
            wires.append(Part.makePolygon(pts + pts[:1]))
    if not wires:
        return []
    try:
        points, faces = Part.makeFace(wires, "Part::FaceMakerBullseye").tessellate(0.01)
    except Exception as _fw_err:
        _fw_log("drawdxfnotes.py:fill", _fw_err)
        return []
    return [tuple((points[i].x, points[i].y) for i in f) for f in faces]


def _seen(colour, opacity="1"):
    """The #rrggbb a colour has on white paper, None when it is not drawn or as good as white."""
    if not colour or colour == "none":
        return None
    c = QtGui.QColor(colour)
    try:
        k = max(0.0, min(1.0, float(opacity)))
    except ValueError:
        k = 1.0
    if not c.isValid() or k <= 0:
        return None
    c = QtGui.QColor(*[int(round(255 - (255 - x) * k)) for x in (c.red(), c.green(), c.blue())])
    return None if c.lightness() > LIGHT else c.name()


_WIDTHS = {}


def _font(family, bold=False):
    """A font of size 1000. family: as Qt's SVG renderer takes it, a list of names is one name to it (and it draws with
    what the system has for that)."""
    f = QtGui.QFont()
    f.setFamily(family)
    f.setPixelSize(1000)
    f.setBold(bold)
    return f


def _width(text, family, bold=False):
    """How wide text is in a font of size 1, and how high its capitals are."""
    key = (family, bold)
    if key not in _WIDTHS:
        _WIDTHS[key] = QtGui.QFontMetricsF(_font(family, bold))
    return _WIDTHS[key].horizontalAdvance(text) / 1000.0, _WIDTHS[key].capHeight() / 1000.0


# what Arial has of the symbol range (U+2100 to U+2BFF); the others (geometric tolerance, counterbore, depth...) are drawn
_ARIAL = set("\u2105\u2113\u2116\u2122\u2126\u212e\u215b\u215c\u215d\u215e\u2190\u2191\u2192\u2193\u2194\u2195\u21a8\u2202"
             "\u2206\u220f\u2211\u2212\u2215\u2219\u221a\u221e\u221f\u2229\u222b\u2248\u2260\u2261\u2264\u2265\u2300\u2302"
             "\u2310\u2320\u2321\u25a0\u25a1\u25aa\u25ab\u25ac\u25b2\u25ba\u25bc\u25c4\u25ca\u25cb\u25cf\u25d8\u25d9\u25e6"
             "\u263a\u263b\u263c\u2640\u2642\u2660\u2663\u2665\u2666\u266a\u266b")


def _drawn(ch):
    """True for a sign the file's font has not: it is drawn, not written."""
    return "\u2100" <= ch <= "\u2bff" and ch not in _ARIAL


def _glyph(ch, family, bold):
    """The triangles of a sign in a font of size 1 (Y down)."""
    path = QtGui.QPainterPath()
    path.addText(QtCore.QPointF(0, 0), _font(family, bold), ch)
    return _filled([[(q.x() / 1000.0, q.y() / 1000.0) for q in poly] for poly in path.toSubpathPolygons(QtGui.QTransform())])


def text_entities(text, place, size, angle, layer, colour=None, family="osifont", anchor="start", bold=False,
                  font="TrueType"):
    """text as high and as wide as it is on the sheet, as TEXT entities: a DXF text's height is its capitals', and the
    file's font (Arial, or AutoCAD's txt) is wider than the sheet's. Signs that font has not are drawn (SOLID).
    place: sheet mm; size: the font's; angle: degrees, counterclockwise."""
    f = drawdxf._fmt
    runs = []
    for ch in text:
        d = _drawn(ch)
        if runs and runs[-1][0] == d and not d:
            runs[-1][1] += ch
        else:
            runs.append([d, ch])
    at = 0.0
    if len(runs) > 1 or (runs and runs[0][0]):
        at = {"middle": -0.5, "end": -1.0}.get(anchor, 0.0) * _width(text, family, bold)[0]
        anchor = "start"
    c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    out = []
    for d, run in runs:
        x, y = place[0] + at * size * c, place[1] + at * size * s
        w, cap = _width(run, family, bold)
        at += w
        if d:
            for tri in _glyph(run, family, bold):
                e = [(0, "SOLID"), (8, layer)] + _colour(colour)
                for n, (px, py) in enumerate(tri + tri[2:]):
                    e += [(10 + n, f(x + size * (px * c + py * s))), (20 + n, f(y + size * (px * s - py * c))),
                          (30 + n, "0.0")]
                out.append(e)
            continue
        if not run.strip():
            continue
        w0, cap0 = _width(run.replace("\u2300", "\u00d8"), "Arial") if font == "TrueType" else (0.95 * len(run), 1.0)
        k = (w / cap) / (w0 / cap0) if min(w, w0, cap, cap0) > 0 else 1.0
        e = [(0, "TEXT"), (8, layer)] + _colour(colour)
        e += [(10, f(x)), (20, f(y)), (30, "0.0"), (40, f(size * cap)), (1, run)]
        if abs(angle) > 1e-3:
            e.append((50, f(angle)))
        if abs(k - 1.0) > 0.005:
            e.append((41, f(round(max(0.3, min(2.0, k)), 3))))
        j = {"middle": "1", "end": "2"}.get(anchor)
        if j:
            e += [(72, j), (11, f(x)), (21, f(y)), (31, "0.0")]
        out.append(e)
    return out


def _colour(colour):
    n = drawdxf.aci(colour) if colour else 7
    return [(62, str(n))] if n != 7 else []


def _joined(lines):
    """Level and upright lines without those drawn twice, the ones that touch in one: a table's cells share their edges."""
    out, rows = [], {}
    for a, b, tail in lines:
        for i in (0, 1):
            if abs(a[i] - b[i]) < 1e-4:
                rows.setdefault((i, round(a[i], 3), tuple(tail)), []).append(sorted((a[1 - i], b[1 - i])))
                break
        else:
            out.append((a, b, tail))
    for (i, at, tail), spans in sorted(rows.items(), key=lambda r: r[0][:2]):
        spans.sort()
        got = [list(spans[0])]
        for lo, hi in spans[1:]:
            if lo <= got[-1][1] + 1e-3:
                got[-1][1] = max(got[-1][1], hi)
            else:
                got.append([lo, hi])
        for lo, hi in got:
            out.append(((at, lo), (at, hi), tail) if i == 0 else ((lo, at), (hi, at), tail))
    return out


def svg_entities(svg, layer, texts=None, own_colour=True, font="TrueType"):
    """What an SVG of Qt's SVG generator (scene units) shows, as DXF entities in sheet mm (Y up) on layer. texts:
    drawpdftext.split_svg's, with their matrix "m" to the scene. own_colour: colours other than black written."""
    root = ET.fromstring(svg)
    f, z = drawdxf._fmt, 1.0 / D.REZ
    ents, lines = [], []

    def put(m, x, y):
        return (m[0] * x + m[2] * y + m[4]) * z, -(m[1] * x + m[3] * y + m[5]) * z

    def size_of(m):
        return math.sqrt(abs(m[0] * m[3] - m[1] * m[2])) * z

    def tags(st, m):
        """The colour, line type and line weight of a stroke."""
        k = size_of(m)
        fixed = st.get("vector-effect") == "non-scaling-stroke"
        try:
            w = float(st.get("stroke-width", "1")) * (z if fixed else k)
        except ValueError:
            w = 0.18
        out = _colour(st["seen"]) if own_colour else []
        dash = _numbers(st.get("stroke-dasharray")) if st.get("stroke-dasharray", "none") != "none" else []
        if dash and sum(dash) > 0:
            out.append((6, drawdxf.dashed([d * (z if fixed else k) for d in dash])))
        return out + [(370, str(drawdxf.lineweight(max(w, 0.05))))]

    def stroke(polys, st, m):
        t = tags(st, m)
        for pts, closed in polys:
            pts = [put(m, *p) for p in pts]
            if len(pts) == 2:
                lines.append((pts[0], pts[1], t))
            elif len(pts) > 2:
                ents.extend(drawdxf._lwpolyline([(8, layer)] + t, pts, closed))

    def fill(polys, st, m):
        c = _seen(st.get("fill"), st.get("fill-opacity", "1"))
        if c is None:
            return
        outlined = st.get("seen") is not None
        if QtGui.QColor(c).lightness() < DARK:
            areas = [[put(m, *p) for p in pts] for pts, _c in polys if len(pts) > 2]
            tris = (_triangles(areas[0]) if len(areas) == 1 else []) or _filled(areas)
            if tris:
                for a, b, d in tris:
                    e = [(0, "SOLID"), (8, layer)] + (_colour(c) if own_colour else [])
                    for n, p in enumerate((a, b, d, d)):
                        e += [(10 + n, f(p[0])), (20 + n, f(p[1])), (30 + n, "0.0")]
                    ents.append(e)
            elif not outlined:
                stroke([(p, True) for p, _c in polys], dict(st, seen=c, **{"stroke-width": "0"}), m)

    def walk(el, m, st):
        tag = el.tag.split("}")[-1]
        if tag in ("defs", "title", "desc", "metadata", "clipPath"):
            return
        m = drawdxf._mat(m, drawdxf._transform(el.get("transform")))
        st = dict(st)
        for k, v in el.attrib.items():
            st[k] = v
        st["seen"] = _seen(st.get("stroke"), st.get("stroke-opacity", "1"))
        num = lambda k: float(st.get(k) or 0)               # noqa: E731
        tol = FLAT / max(size_of(m), 1e-9)
        polys, box = None, False
        if tag == "path":
            polys = _path(st.get("d"), tol)
        elif tag in ("polyline", "polygon", "line"):
            v = _numbers(st.get("points")) if tag != "line" else [num("x1"), num("y1"), num("x2"), num("y2")]
            pts = list(zip(v[::2], v[1::2]))
            shut = tag == "polygon" or (len(pts) > 3 and pts[0] == pts[-1])
            polys = [(pts[:-1] if shut and pts[0] == pts[-1] else pts, shut)] if len(pts) > 1 else []
        elif tag == "rect":
            x, y, w, h = num("x"), num("y"), num("width"), num("height")
            polys, box = [([(x, y), (x + w, y), (x + w, y + h), (x, y + h)], True)], True
        elif tag in ("circle", "ellipse"):
            x, y = num("cx"), num("cy")
            rx, ry = (num("r"),) * 2 if tag == "circle" else (num("rx"), num("ry"))
            even = abs(rx - ry) < 1e-6 * max(rx, ry, 1e-9) and abs(math.hypot(m[0], m[1]) - math.hypot(m[2], m[3])) < \
                1e-6 * math.hypot(m[0], m[1])
            n = max(12, int(math.ceil(math.pi / math.acos(max(0.0, 1 - min(tol / max(rx, ry, 1e-9), 0.5))))))
            polys = [([(x + rx * math.cos(2 * math.pi * i / n), y + ry * math.sin(2 * math.pi * i / n)) for i in range(n)],
                      True)]
            if even and st["seen"]:
                c = put(m, x, y)
                ents.append([(0, "CIRCLE"), (8, layer)] + tags(st, m) + [(10, f(c[0])), (20, f(c[1])), (30, "0.0"),
                                                                         (40, f(rx * size_of(m)))])
                fill(polys, st, m)
                return
        elif tag == "text":
            c = _seen(st.get("fill"), st.get("fill-opacity", "1"))
            text = "".join(el.itertext())
            if c and text.strip():
                lead = len(text) - len(text.lstrip())
                fam = st.get("font-family") or "osifont"
                size = num("font-size")
                shift = _width(text[:lead], fam)[0] * size if lead else 0.0
                write(text.strip(), drawdxf._mat(m, (1, 0, 0, 1, num("x") + shift, num("y"))), size, c, fam, "start",
                      st.get("font-weight"))
            return
        if polys:
            fill(polys, st, m)
            if st["seen"]:
                if box:
                    t = tags(st, m)
                    pts = [put(m, *p) for p in polys[0][0]]
                    lines.extend((a, b, t) for a, b in zip(pts, pts[1:] + pts[:1]))
                else:
                    stroke(polys, st, m)
        for ch in el:
            walk(ch, m, st)

    def write(text, m, size, colour, family, anchor, weight):
        ents.extend(text_entities(text, put(m, 0, 0), size * size_of(m), -math.degrees(math.atan2(m[1], m[0])), layer,
                                  colour if own_colour else None, family, anchor,
                                  str(weight).lower() in ("bold", "700", "800", "900"), font))

    walk(root, (1, 0, 0, 1, 0, 0), {})
    for w in texts or []:
        c = _seen(w["fill"])
        if c:
            write(w["text"], w["m"], w["size"], c, w["family"], w["anchor"], w["weight"])
    for a, b, t in _joined(lines):
        ents.append([(0, "LINE"), (8, layer)] + list(t) + [(10, f(a[0])), (20, f(a[1])), (30, "0.0"),
                                                           (11, f(b[0])), (21, f(b[1])), (31, "0.0")])
    return ents


def format_entities(svg_path, values=None, layer=drawdxf.FORMAT_LAYER, font="TrueType"):
    """The sheet format at svg_path as DXF entities in sheet mm (Y up), on layer: its lines, curves and filled shapes, and
    its texts (the title block fields with their values from values {field: value})."""
    from . import drawpdftext
    try:
        from PySide import QtSvg
    except ImportError:
        from PySide6 import QtSvg
    data, texts = drawpdftext.split_svg(svg_path, values or {})
    vb = drawpdftext._view_box(svg_path)
    pic = QtSvg.QSvgRenderer(QtCore.QByteArray(data))
    if not pic.isValid() or not vb or min(vb[2:]) <= 0:
        raise RuntimeError("the sheet format can not be read")
    pic.setViewBox(QtCore.QRectF(*vb))
    z, h = D.REZ, vb[1] + vb[3]                 # user units are mm; the sheet's lower left corner is 0, 0
    with _Sketch() as s:
        pic.render(s.painter, QtCore.QRectF(vb[0] * z, (vb[1] - h) * z, vb[2] * z, vb[3] * z))
        out = svg_entities(s.text(), layer, None, False, font)
    for t in texts:                             # with the font the PDF has
        if _seen(t["fill"]):
            out += text_entities(t["text"].strip("\n"), (t["x"], h - t["y"]), t["size"], -t["angle"], layer, None,
                                 drawpdftext._family(t["family"]), t["anchor"],
                                 str(t["weight"]).lower() in ("bold", "700", "800", "900"), font)
    return out


# --------------------------------------------------------------------------- the sheet
class Sheet(object):
    """What a sheet shows, for drawdxf.convert: entities (what TechDraw's DXF leaves out, each on the layer of its object:
    its name, which drawdxf.sheet_layers, the view blocks and the custom map go by), dims ({dimension: its picture}),
    texts ({dimension: its text, tolerances included}), hidden (names), captions (the views whose label is in entities) and
    own (names: entities has what TechDraw's DXF has of them too)."""

    def __init__(self, page, gone=None):
        self.page, self.hidden = page, hidden(page) if gone is None else gone
        self.entities, self.dims, self.texts, self.captions, self.own = [], {}, {}, set(), set()


def _said(it):
    """The text an item draws, its lines apart."""
    if not it.isVisible():
        return ""
    lines = {}
    for e in ET.fromstring(_svg_of([it])).iter():
        if e.tag.split("}")[-1] == "text":
            lines.setdefault(round(float(e.get("y") or 0), 1), []).append("".join(e.itertext()))
    return "\n".join("".join(lines[y]).strip() for y in sorted(lines)).strip()


def _dimension_text(it, r12):
    """What a dimension says on the sheet, as the text of a DXF dimension: its value (each line), its tolerances over each
    other, its unit. "" when it says nothing."""
    for label in it.childItems():
        for group in label.childItems():
            if group.type() != 10:              # QGraphicsItemGroup: value, upper and lower tolerance, unit
                continue
            said = [_said(c) for c in group.childItems()] + [""] * 4
            if not any(said):
                continue
            if r12:                             # one line, no codes in it
                return " ".join(x for x in (said[0].replace("\n", " "), "/".join(x for x in said[1:3] if x), said[3]) if x)
            value, over, under, unit = [re.sub(r"([\\{}])", r"\\\1", x) for x in said[:4]]
            stack = "{\\H0.7x;\\S%s^ %s;}" % (over, under) if over or under else ""
            return "\\P".join(value.split("\n")) + stack + unit
    return ""


def sheet(page, font="TrueType", r12=False, gone=None):
    """The Sheet of page. It is drawn from the sheet's window, which is opened when it is not. gone: hidden(page), when it
    was asked for before something on the sheet was shown for the file."""
    from . import drawcropdxf, drawexport
    out = Sheet(page, gone)
    shown = [o for o in _tree(page) if o.Name not in out.hidden]
    dims = [o for o in shown if o.isDerivedFrom("TechDraw::DrawViewDimension")]
    views = [o for o in shown if o.isDerivedFrom("TechDraw::DrawViewPart")]
    marked = {v.Name for v in marked_views(page)}
    alone = [o for o in left_out(page) if o.Name not in out.hidden]
    named = [v for v in views if str(getattr(v, "Caption", "") or "").strip()]
    if not (alone or dims or named or any(v.Name in marked for v in views)):
        return out
    mdi = active = None
    try:
        import FreeCADGui as Gui
        mdi = Gui.getMainWindow().findChild(QtWidgets.QMdiArea)
        active = mdi.activeSubWindow() if mdi is not None else None
    except Exception as _fw_err:
        _fw_log("drawdxfnotes.py:window", _fw_err)
    picked = []
    scene = drawexport._scene(page)
    if scene is None:
        raise RuntimeError("the sheet has no window")

    def warn(o, error, what="%s is not in the DXF"):
        App.Console.PrintWarning("FreeCAD: %s: %s\n" % (what % o.Label, error))
    try:
        picked = list(scene.selectedItems())
        for it in picked:
            it.setSelected(False)               # a picked item is drawn in the selection colour
        by_name = {}
        for it in scene.items():
            n = it.data(1)
            if n:
                by_name.setdefault(str(n), it)

        def item(o):
            it = by_name.get(o.Name)
            return it if it is not None and it.isVisible() else None

        def own(o):                             # on a layer: in that layer's colour
            return not (getattr(o, "SWLayer", "") or getattr(o, "FWLayer", ""))

        def caption(it):
            return [c for c in it.childItems() if _kind(c) == CAPTION and c.isVisible()]
        for o in alone:
            it = item(o)
            if it is None:
                continue
            try:
                got = _symbol(o, it)
                if got is None:
                    got = (_svg_of(list(_parts(it))), None)
                elif caption(it):
                    out.entities += svg_entities(_svg_of(caption(it)), o.Name, None, own(o), font)
                out.entities += svg_entities(got[0], o.Name, got[1], own(o), font)
                out.own.add(o.Name)
            except Exception as error:
                warn(o, error)
        for o in dims:
            it = item(o)
            if it is None:
                continue
            try:
                parts = [p for p in _parts(it) if p is not it]
                got = svg_entities(_svg_of(parts), o.Name, None, own(o), font)
                if got:
                    out.dims[o.Name] = got
                    out.texts[o.Name] = _dimension_text(it, r12)
            except Exception as error:
                warn(o, error, "the DXF has the plain form of %s")
        for v in views:
            it = item(v)
            if it is None:
                continue
            try:
                if v in named:
                    out.entities += svg_entities(_svg_of(caption(it)), v.Name, None, own(v), font)
                    out.captions.add(v.Name)
                if v.Name not in marked:
                    continue
                # a view's own children: its edges are path items; section lines, detail circles, break lines are groups
                groups = [c for c in it.childItems() if isinstance(c, QtWidgets.QGraphicsItemGroup) and not c.data(1)]
                parts = [p for g in sorted(groups, key=lambda c: c.zValue()) for p in _parts(g, False)]
                for e in svg_entities(_svg_of(parts), v.Name, None, own(v), font) if parts else []:
                    w = drawdxf._tag(e, 370)    # a cropped view's marks end at the crop, as on the sheet
                    out.entities += [q if w is None or drawdxf._tag(q, 370) is not None else q[:2] + [(370, w)] + q[2:]
                                     for q in drawcropdxf.cut_entities(page, [e])]
            except Exception as error:
                warn(v, error, "the marks on %s are not in the DXF")
    finally:
        for it in picked:
            try:
                it.setSelected(True)
            except Exception as _fw_err:
                _fw_log("drawdxfnotes.py:pick", _fw_err)
        try:
            if active is not None and mdi.activeSubWindow() is not active:
                mdi.setActiveSubWindow(active)
        except Exception as _fw_err:
            _fw_log("drawdxfnotes.py:window back", _fw_err)
    return out
