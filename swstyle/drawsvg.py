# SPDX-License-Identifier: LGPL-2.1-or-later
"""FreeWorks drawings: a sheet as SVG, for Save As SVG and for black and white PDFs and prints.

FreeCAD's own SVG export (TechDrawGui.exportPageAsSvg) and PDF export (exportPageAsPdf) must not be used: they switch the
Screen Mode setting, FreeCAD then draws every sheet it ever opened, and it ends when one of them belongs to a drawing that
was closed since.

Qt's SVG writer draws the sheet instead. It loses two things without a word:
- What a frame cuts off. A cropped view came out whole.
- That a shape has no outline, when the shape comes from an SVG itself (notes, tables, the mask of a crop, the sheet format):
  each got a black line round it, 1 mm wide round the mask.
- The dashes of lines thinner than half a unit (a cutting line's in a symbol): they came out several times too long.
Drawn has all three right: the frames are marked while the sheet is drawn, shapes without an outline get one without a
width, and the dashes are corrected in what Qt wrote.

Qt's PDF writer has the second fault too (an arrowhead 1 mm wide came out 2 mm wide): outlines() is for that.
"""

import contextlib
import re
import uuid
import xml.etree.ElementTree as ET

from PySide import QtCore, QtGui, QtWidgets

from . import drawings as D

try:
    from PySide import QtSvg
except ImportError:
    from PySide6 import QtSvg

SHAPES = "path", "line", "polyline", "polygon", "rect", "circle", "ellipse"
DASHES = re.compile(r'(stroke-dasharray=")([^"]+)("[^<>]*? stroke-width=")([^"]+)"')
MARK = r"<text[^<>]*>\s*%s (from|to) (\d+)\s*</text>"


def outlined(svg):
    """(svg as bytes, how many of its shapes have no outline): those get an outline that is 0 wide."""
    from . import drawpdftext
    root, n = ET.fromstring(svg), 0

    def walk(el, stroke):
        nonlocal n
        stroke = drawpdftext._get(el, "stroke", stroke)
        if el.tag.split("}")[-1] in SHAPES and (stroke or "none").strip().lower() in ("none", "transparent"):
            style = drawpdftext._style(el)
            if style:
                el.set("style", ";".join("%s:%s" % kv for kv in style.items() if kv[0] not in ("stroke", "stroke-width")))
            el.set("stroke", "#000000")
            el.set("stroke-width", "0")
            n += 1
        for child in el:
            walk(child, stroke)
    walk(root, None)
    return ET.tostring(root, encoding="utf-8"), n


class _Picture(QtWidgets.QGraphicsItem):
    """Draws an SVG in place of the sheet item it is put in."""

    def __init__(self, svg, item):
        super().__init__()
        self.box = item.boundingRect()
        self.renderer = QtSvg.QSvgRenderer(QtCore.QByteArray(svg))

    def boundingRect(self):
        return self.box

    def paint(self, painter, _option, _widget=None):
        self.renderer.render(painter, self.box)


def _svg_item(group, size):
    """The item among a symbol's own that draws its SVG: it is as large as the SVG."""
    todo = [group]
    while todo:
        it = todo.pop(0)
        if it is not group and it.isVisible() and it.boundingRect() == QtCore.QRectF(QtCore.QPointF(0, 0), QtCore.QSizeF(size)):
            return it
        todo += it.childItems()
    return None


def _put_outlines(page, scene):
    """The symbols with shapes that have no outline draw a copy that says so in a way Qt keeps. [(item, copy)]"""
    groups, out = {}, []
    for it in scene.items():
        if it.data(1):                      # only a view's own group carries its name
            groups.setdefault(str(it.data(1)), it)
    for o in page.Views:
        svg = str(getattr(o, "Symbol", "") or "").encode("utf-8")
        if not svg or o.Name not in groups:
            continue
        item = _svg_item(groups[o.Name], QtSvg.QSvgRenderer(QtCore.QByteArray(svg)).defaultSize())
        try:
            svg, n = outlined(svg)
        except ET.ParseError:
            continue
        if n and item is not None:
            picture = _Picture(svg, item)
            item.setFlag(QtWidgets.QGraphicsItem.ItemHasNoContents, True)
            picture.setParentItem(item)
            out.append((item, picture))
    return out


def _take_outlines(scene, pictures):
    for item, picture in pictures:
        scene.removeItem(picture)
        item.setFlag(QtWidgets.QGraphicsItem.ItemHasNoContents, False)


def is_pdf(painter):
    return painter.paintEngine().type() == QtGui.QPaintEngine.Type.Pdf


@contextlib.contextmanager
def outlines(page, scene, painter):
    """While page's sheet is drawn with painter: its symbols come out right in a PDF."""
    pictures = _put_outlines(page, scene) if is_pdf(painter) else []
    try:
        yield
    finally:
        _take_outlines(scene, pictures)


def _dashes(m):
    """Qt writes dashes in line widths, times the width; but times 1 where the width rounds to 0."""
    width = float(m.group(4))
    if not 0 < width < 0.5:
        return m.group(0)
    return '%s%s%s%s"' % (m.group(1), ",".join("%.6g" % (float(d) * width) for d in m.group(2).split(",")), m.group(3), m.group(4))


class Drawn:
    """The part src of page's sheet, drawn as SVG into a picture of width x height units. also(painter), if given, draws over
    it. pieces: [(the frames it is cut off by, SVG groups)] in the order they are drawn."""

    def __init__(self, page, scene, src, width, height, high=True, also=None, title="", description="", resolution=None):
        self.scene, self.src = scene, src
        self.scale = min(width / src.width(), height / src.height())
        self.frames, self.marks, self.pictures = [], [], []
        self.word = uuid.uuid4().hex            # what the marks say: no note on the sheet says the same
        buf = QtCore.QBuffer()
        buf.open(QtCore.QIODevice.WriteOnly)
        gen = QtSvg.QSvgGenerator()
        gen.setOutputDevice(buf)
        gen.setTitle(title)
        gen.setDescription(description)
        if resolution:
            gen.setResolution(resolution)
        gen.setSize(QtCore.QSize(int(round(width)), int(round(height))))
        gen.setViewBox(QtCore.QRectF(0, 0, width, height))
        painter = QtGui.QPainter(gen)
        try:
            self._mark()
            self.pictures = _put_outlines(page, scene)
            painter.setRenderHint(QtGui.QPainter.Antialiasing, bool(high))
            scene.render(painter, QtCore.QRectF(0, 0, width, height), src, QtCore.Qt.KeepAspectRatio)
            if also is not None:
                also(painter)
        finally:
            painter.end()
            self._clear()
        self._split(bytes(buf.data()).decode("utf-8"))

    def _mark(self):
        """Two texts among the contents of each frame that cuts something off: the first and the last thing it draws."""
        for it in self.scene.items():
            if not it.flags() & QtWidgets.QGraphicsItem.ItemClipsChildrenToShape or not it.isVisible():
                continue
            inside = [c for c in it.childItems()
                      if c.isVisible() and not (c.childrenBoundingRect() | c.boundingRect()).isEmpty()]
            if not inside:
                continue
            frame = QtGui.QTransform.fromScale(self.scale, self.scale).map(
                it.mapToScene(it.shape()).translated(-self.src.x(), -self.src.y()))
            for word, z in (("from", min(c.zValue() for c in inside) - 1), ("to", max(c.zValue() for c in inside) + 1)):
                mark = QtWidgets.QGraphicsSimpleTextItem("%s %s %d" % (self.word, word, len(self.frames)))
                mark.setZValue(z)
                mark.setPos(it.boundingRect().center())
                mark.setParentItem(it)
                self.marks.append(mark)
            self.frames.append(frame)

    def _clear(self):
        for mark in self.marks:
            self.scene.removeItem(mark)
        _take_outlines(self.scene, self.pictures)
        self.marks, self.pictures = [], []

    def _split(self, svg):
        svg = DASHES.sub(_dashes, svg)
        first = svg.index("<g", svg.index("</defs>"))
        self.head = svg[:svg.index(">", first) + 1]             # up to the group that holds all others, one after the other
        body = svg[len(self.head):svg.rindex("</g>")]
        self.pieces, within, at, group = [], [], 0, ""
        marks = list(re.finditer(MARK % self.word, body))
        for mark in marks:
            self.pieces.append((tuple(within), group + body[at:mark.start()] + "</g>\n"))
            start = body.rindex("<g", 0, mark.start())
            group, at = body[start:body.index(">", start) + 1], mark.end()
            word, n = mark.group(1), int(mark.group(2))
            within = within + [n] if word == "from" else [k for k in within if k != n]
        self.pieces.append((tuple(within), group + body[at:]))
        if sorted(int(m.group(2)) for m in marks) != sorted(list(range(len(self.frames))) * 2) or within:
            raise RuntimeError("a cropped view could not be written")

    def documents(self):
        """[(the frames it is cut off by, a whole SVG)]."""
        return [([self.frames[n] for n in within], self.head + body + "</g>\n</svg>\n") for within, body in self.pieces]

    def text(self):
        """One SVG with everything in it."""
        head, body = self.head, []
        for within, groups in self.pieces:
            body += ['<g clip-path="url(#cut%d)">\n' % n for n in within] + [groups] + ["</g>\n"] * len(within)
        if self.frames:                 # SVG Tiny, which Qt writes, has no frames
            head = head.replace(' version="1.2" baseProfile="tiny"', ' version="1.1"', 1).replace("</defs>", "".join(
                '<clipPath id="cut%d"><path clip-rule="%s" d="%s"/></clipPath>\n' % (
                    n, "evenodd" if f.fillRule() == QtCore.Qt.OddEvenFill else "nonzero", _data(f))
                for n, f in enumerate(self.frames)) + "</defs>", 1)
        return head + "".join(body) + "</g>\n</svg>\n"


def _data(path):
    """A QPainterPath as the data of an SVG path."""
    kinds = QtGui.QPainterPath.ElementType
    letter = {kinds.MoveToElement: "M", kinds.LineToElement: "L", kinds.CurveToElement: "C", kinds.CurveToDataElement: ""}
    points = [path.elementAt(i) for i in range(path.elementCount())]
    return " ".join("%s%.7g,%.7g" % (letter[e.type], e.x, e.y) for e in points)


def write(path, page, scene, width, height):
    """page's sheet (width x height mm) as an SVG file of that size, its texts as text."""
    from . import drawpdftext, drawprint
    target = QtCore.QRectF(0, 0, width * D.REZ, height * D.REZ)     # a unit is a unit of the sheet, a tenth of a millimetre
    src = QtCore.QRectF(D.to_scene(0, height), D.to_scene(width, 0))
    with drawpdftext.RealText(page, scene) as texts, drawprint.only_drawing(scene):
        drawn = Drawn(page, scene, src, target.width(), target.height(), also=lambda p: texts.draw(p, target, src),
                      title=page.Label, description=page.Document.Label, resolution=int(round(D.REZ * 25.4)))
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(drawn.text())
    return path
