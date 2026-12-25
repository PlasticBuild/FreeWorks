# SPDX-License-Identifier: LGPL-2.1-or-later
"""DXF/DWG Import, Create new drawing: what a file has beside its geometry, on the new sheet.

- its sheet format (the lines and texts on layer FORMAT) becomes the sheet format of the new sheet;
- lines keep their color, thickness and style (as the Line Format toolbar sets them);
- notes become notes;
- a dimension becomes a dimension of the view when the file's points are on the view's lines and it measures what the file
  says. Its text goes on following the lines when it is their size, else it is the file's. Any other dimension comes in as
  the file draws it.
"""
import collections
import math
import os
import re
import tempfile
from xml.sax.saxutils import escape

import FreeCAD as App
import FreeCADGui as Gui

V = App.Vector
NEAR = 0.02             # mm on the sheet: this near is the same place
SHORT = 10.0            # a center or phantom line up to this long (a center mark's) is drawn unbroken, as other programs do
MANY = 100              # more notes than this come in as one annotation: a sheet with a symbol for each is slow
THIN = 0.18             # mm: dimensions drawn as the file has them
PAPER = ((210, 297), (297, 420), (420, 594), (594, 841), (841, 1189), (215.9, 279.4), (215.9, 355.6), (279.4, 431.8),
         (431.8, 558.8), (558.8, 863.6), (863.6, 1117.6))


# ---------------------------------------------------------------- texts
def _cap(family="osifont"):
    """The height of a capital, for a font size of 1. A DXF gives a text's height as that of its capitals."""
    from . import drawdxfnotes
    return drawdxfnotes._width("H", family)[1] or 0.7


def _spot(text, m):
    """(anchor, height of the capitals, angle in degrees) of a dxfread.Text on the sheet; m: from the file to the sheet."""
    m = m.multiply(text.place)
    o = m.multVec(text.point)
    along, up = m.multVec(text.point + text.along) - o, m.multVec(text.point + V(-text.along.y, text.along.x, 0)) - o
    return o, text.height * up.Length, math.degrees(math.atan2(along.y, along.x))


def _wrapped(text):
    """An MTEXT with a width breaks its lines between words, as in the program that made it."""
    from . import drawdxfnotes
    if not text.width or text.height <= 0:
        return text
    room, out = 1.03 * text.width * _cap() / text.height, []
    for line in text.lines:
        row = ""
        for word in line.split(" "):
            longer = row + " " + word if row else word
            if row.strip() and drawdxfnotes._width(longer, "osifont")[0] > room:
                out.append(row)
                longer = word
            row = longer
        out.append(row)
    return text._replace(lines=out)


def _lines_down(text, cap, size):
    """How far the first line is below the anchor, in mm."""
    last = 1.4 * size * (len(text.lines) - 1)
    return {"base": 0.0, "bottom": -last, "middle": (cap - last) / 2, "top": cap}[text.valign]


def _text_svg(text, m, origin=V(0, 0, 0)):
    """The text as SVG, mm, Y down from origin."""
    o, cap, angle = _spot(text, m)
    size = cap / _cap()
    anchor = {-1: "start", 0: "middle", 1: "end"}[text.halign]
    down = _lines_down(text, cap, size)
    rows = ['<text x="0" y="%g" font-family="osifont, Arial" font-size="%g" text-anchor="%s">%s</text>'
            % (down + 1.4 * size * n, size, anchor, escape(line)) for n, line in enumerate(text.lines) if line.strip()]
    return '<g transform="translate(%g %g) rotate(%g)">%s</g>' % (o.x - origin.x, origin.y - o.y, -angle, "".join(rows))


def add_note(page, text, m):
    from . import drawannot as DA
    o, cap, angle = _spot(text, m)
    size, said = cap / _cap(), "\n".join(text.lines)
    f = {"align": {-1: "Left", 0: "Center", 1: "Right"}[text.halign], "angle": round(angle, 6), "size": round(size, 4),
         "border": "None"}
    _lines, width = DA.note_lines(said, f["size"], 0.0, f["align"], DA.drawn_font("osifont, Arial", page.Document), "")
    high = 1.4 * size * len(text.lines)
    right, up = -text.halign * width / 2, 1.1 * size - high / 2 - _lines_down(text, cap, size)
    a = math.radians(angle)
    at = (o.x + right * math.cos(a) - up * math.sin(a), o.y + right * math.sin(a) + up * math.cos(a))
    body, reach = DA.note_svg(said, at, doc=page.Document, **f)
    n = 1 + sum(getattr(x, "SWAnnotation", "") == "Note" for x in page.Document.Objects)
    s = DA.svg_symbol(page, "Note", body, reach, at, "Note%d" % n, "Note")
    for kind, name, value in (("App::PropertyString", "SWText", said), ("App::PropertyVector", "SWTip", V(0, 0, -1)),
                              ("App::PropertyString", "SWNoteFormat", "%(align)s|%(angle)g|%(size)g|%(border)s" % f)):
        s.addProperty(kind, name, "FreeCAD", "note")
        setattr(s, name, value)
    return s


# ---------------------------------------------------------------- pictures
def _hex(colour):
    return "#%02x%02x%02x" % tuple(int(round(255 * c)) for c in colour or (0, 0, 0))


def _edge_svg(edge, origin, look=None, width=THIN):
    if edge.ShapeType != "Edge":
        return ""
    points = [v.Point for v in edge.Vertexes] if edge.Curve.TypeId == "Part::GeomLine" else edge.discretize(Deflection=0.02)
    _style, weight, colour = look or (1, None, None)
    return '<polyline points="%s" fill="none" stroke="%s" stroke-width="%g"/>' % (
        " ".join("%g,%g" % (p.x - origin.x, origin.y - p.y) for p in points), _hex(colour), weight or width)


def _picture(page, name, label, kind, edges, fills, texts, m):
    """What the file draws as one annotation of the sheet. edges and fills are in sheet mm."""
    from . import drawannot as DA
    box = App.BoundBox()
    for e in edges:
        box.add(e.BoundBox)
    for p in [p for corners in fills for p in corners]:
        box.add(p)
    for t in texts:
        o, cap, angle = _spot(t, m)
        a, wide = math.radians(angle), DA._text_width("\n".join(t.lines), cap / _cap())
        for k in {-1: (0, 1), 0: (-.5, .5), 1: (-1, 0)}[t.halign]:
            p = o + V(math.cos(a), math.sin(a), 0) * (k * wide)
            box.add(App.BoundBox(p.x - cap, p.y - cap, 0, p.x + cap, p.y + cap, 0))
    c = box.Center
    body = "".join([_edge_svg(e, c) for e in edges] +
                   ['<polygon points="%s" fill="#000"/>' % " ".join("%g,%g" % (p.x - c.x, c.y - p.y) for p in f) for f in fills] +
                   [_text_svg(t, m, c) for t in texts])
    reach = DA._Reach(max(box.XLength, box.YLength) / 2 + 1)
    reach.rx, reach.ry = box.XLength / 2 + 1, box.YLength / 2 + 1
    return DA.svg_symbol(page, name, body, reach, (c.x, c.y), label, kind)


# ---------------------------------------------------------------- the sheet format
def sheet_format(edges, texts, m):
    """The path of a sheet format (SVG) with these lines [(edge, look)] and texts, on the smallest paper that holds them, or
    "" when they are not on a sheet whose lower left corner is 0, 0."""
    box = App.BoundBox()
    for e, _look in edges:
        box.add(e.BoundBox)
    if not edges or min(box.XMin, box.YMin) < -0.5:
        return ""
    fits = [(w, h) for size in PAPER for w, h in (size, size[::-1]) if box.XMax <= w + 0.5 and box.YMax <= h + 0.5]
    if not fits:
        return ""
    w, h = min(fits, key=lambda s: s[0] * s[1])
    top = V(0, h, 0)
    body = "\n".join([_edge_svg(e, top, look, 0.25) for e, look in edges] + [_text_svg(t, m, top) for t in texts])
    path = os.path.join(tempfile.mkdtemp(prefix="fw_dxf_"), "Sheet Format.svg")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write('<?xml version="1.0" encoding="UTF-8"?>\n<svg xmlns="http://www.w3.org/2000/svg" xmlns:freecad='
                '"https://www.freecad.org/wiki/index.php?title=Svg_Namespace" width="%gmm" height="%gmm" viewBox="0 0 %g %g">\n'
                '%s\n</svg>\n' % (w, h, w, h, body))
    return path


# ---------------------------------------------------------------- the view's lines
class Lines:
    """The lines and corners of a drawn view on the sheet, by TechDraw's numbers."""

    def __init__(self, view):
        from . import drawings as D, drawviews
        x, y = D.view_position(view)
        k = drawviews.view_scale(view)
        self.view, self.edges, self.corners = view, [], []
        for getter, out in ((view.getEdgeByIndex, self.edges), (view.getVertexByIndex, self.corners)):
            m = App.Matrix()
            m.scale(k, k, k)
            m.move(V(x, y, 0))
            while True:
                try:
                    shape = getter(len(out))
                except Exception:
                    break                       # no more of them
                if shape is None:
                    break
                out.append(_placed(shape, m) if out is self.edges else m.multVec(shape.Point))

    def corner(self, p):
        near = [(q.distanceToPoint(p), i) for i, q in enumerate(self.corners)]
        return "Vertex%d" % min(near)[1] if near and min(near)[0] < NEAR else ""

    def circle(self, centre, r):
        for i, e in enumerate(self.edges):
            c = e.Curve
            if c.TypeId == "Part::GeomCircle" and abs(c.Radius - r) < NEAR and c.Center.distanceToPoint(centre) < NEAR:
                return "Edge%d" % i
        return ""

    def line(self, a, b):
        """The longest straight edge on the line through a and b."""
        found = ("", 0.0)
        way = (b - a)
        if way.Length < NEAR:
            return ""
        way.normalize()
        for i, e in enumerate(self.edges):
            if e.Curve.TypeId == "Part::GeomLine" and len(e.Vertexes) == 2 and e.Length > found[1] and \
                    all((v.Point - a).cross(way).Length < NEAR for v in e.Vertexes):
                found = ("Edge%d" % i, e.Length)
        return found[0]


def add_looks(view, placed, lines):
    """The color, thickness and style of the file's lines on the view's."""
    import Part

    from . import drawlineformat
    usual = collections.Counter(look[1] for _e, look in placed if look and look[0] == 1 and look[1]).most_common(1)
    usual = usual[0][0] if usual else None
    own = [(e, look) for e, look in placed
           if e.ShapeType == "Edge" and look and (look[0] != 1 or look[2] or look[1] not in (None, usual))]
    if not own:
        return
    boxes = [e.BoundBox for e, _look in own]
    width = float(getattr(view.ViewObject, "LineWidth", drawlineformat.DEFAULT[1]))
    table = {}
    for i, edge in enumerate(lines.edges):
        middle = edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2)
        for (e, look), box in zip(own, boxes):
            if box.XMin - NEAR < middle.x < box.XMax + NEAR and box.YMin - NEAR < middle.y < box.YMax + NEAR and \
                    all(e.distToShape(Part.Vertex(p))[0] < NEAR for p in [middle] + [v.Point for v in edge.Vertexes]):
                style, weight, colour = look
                style = 1 if style in (4, 5) and edge.Length <= SHORT else style
                table[i] = (style, width if weight in (None, usual) else max(weight, 0.05), colour or (0.0, 0.0, 0.0))
                break
    if table:
        drawlineformat._store(view, table)
        drawlineformat.apply_view(view)


# ---------------------------------------------------------------- dimensions
KINDS = {0: "Distance", 1: "Distance", 2: "Angle", 3: "Diameter", 4: "Radius"}
NUMBER = re.compile(r"(?<![\d.,])\d+(?:[.,]\d+)?(?![\d])")
# what can stand in a dimension's text beside its number: 2X, a fit or a thread (h7, M8), a tolerance, a second unit
BESIDE = re.compile(r"\d+\s*[xX\u00d7](?!(?!S?R\d)[A-Za-z])|(?<![A-Za-z])(?!S?R\d)[A-Za-z]+\d[\d.,]*|(?:[+\-\u2212\u00b1]\s*|(?<=/))[\d.,]+|[\d.,]+(?=/)|\[[^\]]*\]")
PLAIN_UNITS = (0, 3, 6)         # unit systems that show a length as one number in mm or inches


def _references(entity, m, lines):
    """(kind, [names of the view's lines or corners], what the file's points measure) or None."""
    kind = KINDS.get(entity.whole(70) & 7)
    p = {code: m.multVec(entity.point(code)) for code in (10, 13, 14, 15)}
    if kind == "Diameter":
        refs, size = [lines.circle((p[10] + p[15]) * 0.5, p[10].distanceToPoint(p[15]) / 2)], p[10].distanceToPoint(p[15])
    elif kind == "Radius":
        size = p[10].distanceToPoint(p[15])
        refs = [lines.circle(p[10], size)]
    elif kind == "Distance":
        way = p[14] - p[13]
        if entity.whole(70) & 7 == 0:
            a = math.radians(entity.num(50))
            o = m.multVec(V(0, 0, 0))
            along = (m.multVec(V(math.cos(a), math.sin(a), 0)) - o).normalize()
            kind = "DistanceX" if abs(along.y) < 1e-6 else "DistanceY" if abs(along.x) < 1e-6 else \
                "Distance" if way.cross(along).Length < NEAR else None
            size = abs(way.dot(along))
        else:
            size = way.Length
        refs = [lines.corner(p[13]), lines.corner(p[14])]
    elif kind == "Angle":
        refs, size = [lines.line(p[13], p[14]), lines.line(p[10], p[15])], None
    else:
        return None
    return (kind, refs, size) if kind and all(refs) and len(set(refs)) == len(refs) else None


def _format(said, value, kind, spec):
    """The FormatSpec for the file's text said, and whether it is plain text: no number that the dimension measures. value: as
    the sheet shows it."""
    if said in ("", "<>"):
        return spec, False
    if said.count("<>") == 1 and "%" not in said:
        return said.replace("<>", spec), False
    if "%" in said or value is None:
        return said, True
    at = list(NUMBER.finditer(BESIDE.sub(lambda b: " " * len(b.group(0)), said)))
    if len(at) != 1 or "," in at[0].group(0) or \
            abs(float(at[0].group(0)) - value) > 0.5001 * 10 ** -len(at[0].group(0).partition(".")[2]) + 1e-6:
        return said, True
    places = len(at[0].group(0).partition(".")[2])
    number = "%%.%df" % places if places and at[0].group(0).endswith("0") else "%%.%dw" % max(places, 2)
    if number.endswith("w") and ("%.*f" % (max(places, 2), value)).rstrip("0").rstrip(".") != at[0].group(0):
        number = "%%.%df" % places                      # rounded: the file shows fewer digits than there are
    before, after = said[:at[0].start()], said[at[0].end():]
    return before + number + (after[1:] if kind == "Angle" and after.startswith("\u00b0") else after), False


def _agrees(shown, value):
    """Whether the number in shown, the text that the file draws for a dimension, is value: else the file measures another
    side of an angle or in another way."""
    found = NUMBER.findall(shown.replace(",", "."))
    return not shown or any(abs(float(n) - value) <= 0.5001 * 10 ** -len(n.partition(".")[2]) + 1e-6 for n in found)


def _text_middle(entity, m, drawn):
    """Where the text of a dimension is on the sheet. drawn: (texts of its picture, from the file to the sheet)."""
    if entity.point(11).Length > 0:
        return m.multVec(entity.point(11))
    if not drawn[0]:
        return m.multVec(entity.point(10))
    from . import drawannot as DA
    text = drawn[0][0]
    o, cap, angle = _spot(text, drawn[1])
    along = -text.halign * DA._text_width(text.lines[0], cap / _cap()) / 2
    up = cap * {"base": .5, "bottom": .5, "middle": 0, "top": -.5}[text.valign]
    a = math.radians(angle)
    return o + V(along * math.cos(a) - up * math.sin(a), along * math.sin(a) + up * math.cos(a), 0)


def add_dimension(page, view, entity, m, lines, factor=1.0, drawn=((), None)):
    """The file's dimension as one of the view, or None when it does not measure lines of the view."""
    from . import drawannot as DA, drawdimpm as DP, dxfread, unitspage
    found = _references(entity, m, lines)
    if found is None:
        return None
    kind, refs, size = found
    spot = _text_middle(entity, m, drawn)
    dim = page.Document.addObject("TechDraw::DrawViewDimension", "Dimension")
    page.addView(dim)
    dim.Type = kind
    dim.References2D = [(view, r) for r in refs]
    dim.X, dim.Y = spot.x - float(view.X), spot.y - float(view.Y)
    dim.recompute()
    value = float(dim.getRawValue())
    said = " ".join(dxfread.plain(entity.text(1))).strip()
    shows = " ".join(" ".join(t.lines) for t in drawn[0]).strip() if said in ("", "<>") else ""
    measure = value if kind == "Angle" else value * factor / unitspage.SCHEMA_UNIT[unitspage.schema_of(page.Document)][1]
    said = shows or said                                # with the tolerance and the decimals of the file's style
    if size is not None and abs(value - size) > NEAR or kind == "Angle" and _format(said, value, kind, "")[1] \
            or not _agrees(shows, measure):
        page.removeView(dim)
        page.Document.removeObject(dim.Name)
        return None
    if kind != "Angle" and abs(factor - 1.0) > 1e-9 and (not said or "<>" in said):
        number = ("%.2f" % (value * factor)).rstrip("0").rstrip(".")
        said = (said or "<>").replace("<>", {"Diameter": "\u2300", "Radius": "R"}.get(kind, "") + number)
    if kind != "Angle":
        schema = unitspage.schema_of(page.Document)
        value = value / unitspage.SCHEMA_UNIT[schema][1] if schema in PLAIN_UNITS else None
    spec, plain = _format(said, value, kind, dim.FormatSpec)
    if plain:
        dim.Arbitrary = True
        dim.FormatSpec = spec
    elif spec != dim.FormatSpec:
        places = re.match(r"^([\u2300R]?)%\.(\d)f$", spec)
        if places:                      # decimals of its own, else the drawing's Document Properties set them
            DP.apply(dim, precision=DP.PRECISIONS[min(int(places.group(2)), 5)], text=places.group(1) + DP.DIM)
        DA.set_text(dim, spec)
    dim.recompute()
    return dim


def fill(page, view, reading, layers, m, placed):
    """Everything but the geometry, on page: view shows the geometry placed [(edge, look)]; m: from the file to the sheet.
    view None: the file has notes or dimensions only."""
    from . import drawdocprops, drawready
    if view is not None:
        drawdocprops._RESTORED.add((page.Document.Name, view.Name, id(page.Document)))      # no center marks of ours beside the file's
    texts = [_wrapped(t) for name in layers for t in reading.texts.get(name, ())]
    dims = [d for name in layers for d in reading.dims.get(name, ())]
    drawready.settle()
    if view is not None:
        lines = Lines(view)
        add_looks(view, placed, lines)
    for entity, place in dims:
        whole = m.multiply(place)
        edges, fills, notes = reading.read.picture(entity, place)
        there = {o.Name for o in page.Document.Objects}
        try:
            made = view and add_dimension(page, view, entity, whole, lines, reading.read.dimension_factor(entity), (notes, m)) or None
        except Exception as error:
            App.Console.PrintLog("FreeCAD DXF: dimension: %s\n" % error)
            made = None
            for name in [o.Name for o in page.Document.Objects if o.Name not in there]:
                page.Document.removeObject(name)            # one begun: its picture takes its place
        if made is None:
            if edges or notes:
                n = 1 + sum(getattr(x, "SWAnnotation", "") == "Dimension Picture" for x in page.Document.Objects)
                _picture(page, "DimensionPicture", "Dimension Picture%d" % n, "Dimension Picture",
                         [_placed(e, m) for e in edges], [[m.multVec(p) for p in f] for f in fills], notes, m)
            else:
                App.Console.PrintWarning("FreeCAD: a dimension of the DXF is not on the sheet: the file has no picture of it "
                                         "and it measures no line of the drawing.\n")
    if len(texts) > MANY:
        _picture(page, "Notes", "Notes", "Notes", [], [], texts, m)
    else:
        for t in texts:
            add_note(page, t, m)
    page.Document.recompute()


def _placed(e, m):
    from . import dxfimport
    return dxfimport._moved(e, m)
