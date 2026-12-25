# SPDX-License-Identifier: LGPL-2.1-or-later
"""Reads the model space of a DXF as edges and points by layer, in mm.

FreeCAD's own reader gives a wrong shape without a message in common files: the geometry of a block comes in once more
at the origin beside each place it is used, arcs and circles drawn from behind (extrusion 0, 0, -1, as a mirror command
leaves them) land on the wrong side, and an arc of an ellipse becomes the whole ellipse.

What a DXF can hold and this does not read (hatches, solids ...) is counted in Drawing.left_out. So are the notes and
dimensions in Drawing.texts and dims, which only a new drawing brings in (dxfsheet.py)."""
import codecs
import collections
import math
import re
import struct

import FreeCAD as App
import Part

V = App.Vector
UNIT_MM = {1: 25.4, 2: 304.8, 3: 1609344.0, 4: 1.0, 5: 10.0, 6: 1000.0, 7: 1e6, 8: 2.54e-5, 9: 0.0254, 10: 914.4,
           11: 1e-7, 12: 1e-6, 13: 1e-3, 14: 100.0, 15: 1e4, 16: 1e5}
SMALL = 1e-9
SHORT = 1.5e-7          # no line edge below this: OpenCascade takes its ends for one point
QUIET = {"VIEWPORT", "ATTDEF", "SEQEND", "VERTEX"}      # nothing is lost with these
WORDS = {"TEXT": "note", "MTEXT": "note", "ATTRIB": "note", "DIMENSION": "dimension", "ARC_DIMENSION": "dimension",
         "LARGE_RADIAL_DIMENSION": "dimension", "LEADER": "leader", "MULTILEADER": "leader", "MLEADER": "leader",
         "TOLERANCE": "geometric tolerance", "HATCH": "hatch", "MPOLYGON": "hatch", "SOLID": "filled area", "TRACE": "filled area",
         "IMAGE": "picture", "WIPEOUT": "picture", "XLINE": "construction line", "RAY": "construction line",
         "3DSOLID": "3D body", "BODY": "3D body", "REGION": "3D body", "SURFACE": "3D body", "MESH": "3D body",
         "3DFACE": "3D face", "TABLE": "table", "ACAD_TABLE": "table", "OLE2FRAME": "embedded object"}


class _Entity:
    def __init__(self, tags):
        self.kind, self.tags, self.rows = tags[0][1], tags, []

    def text(self, code, default=""):
        return next((v for k, v in self.tags if k == code), default)

    def num(self, code, default=0.0):
        value = self.text(code, None)
        return default if value is None else float(value)

    def whole(self, code, default=0):
        return int(self.num(code, default))

    def point(self, code, default=(0.0, 0.0, 0.0)):
        return V(self.num(code, default[0]), self.num(code + 10, default[1]), self.num(code + 20, default[2]))

    def points(self, code):
        """Every point of a list that has the same codes again and again (spline poles)."""
        xs = [float(v) for k, v in self.tags if k == code]
        ys = [float(v) for k, v in self.tags if k == code + 10]
        zs = [float(v) for k, v in self.tags if k == code + 20] or [0.0] * len(xs)
        return [V(*p) for p in zip(xs, ys, zs)]


Text = collections.namedtuple("Text", "lines point along height halign valign place width")


def plain(text):
    """The lines of a TEXT, MTEXT or dimension text without its format codes."""
    text = re.sub(r"\\U\+([0-9A-Fa-f]{4})", lambda c: chr(int(c.group(1), 16)), text)
    text = text.replace("\\\\", "\0").replace("\\{", "\1").replace("\\}", "\2")
    text = re.sub(r" ?\\S([^;]*);", lambda s: " " + re.sub(r"\s*[\^#]\s*", "/", s.group(1)).strip("/ "), text)
    text = re.sub(r"\\[ACFHQTWfp][^;\\{}]*;", "", text)
    text = re.sub(r"\\[LlOoKk]", "", text).replace("\\~", " ").replace("^I", " ")
    text = text.replace("{", "").replace("}", "").replace("\0", "\\").replace("\1", "{").replace("\2", "}")
    for code, sign in (("c", "\u2300"), ("d", "\u00b0"), ("p", "\u00b1"), ("u", ""), ("o", ""), ("k", "")):
        text = re.sub("%%" + code, sign, text, flags=re.I)
    return re.split(r"\\P|\n", text.replace("%%%", "%"))


def _style(pattern):
    """The line style (as the Line Format toolbar numbers them) of a DXF line type with these dashes, dots and gaps."""
    drawn = [v for v in pattern if v >= 0]
    if len(pattern) < 2 or not drawn:
        return 1
    if len(set(drawn)) == 1:
        return 2 if drawn[0] > 0 else 3
    return 4 if len(drawn) == 2 else 5


def _sound(read, default):
    """read(), or default when a value in the file is no number: the rest of the file is still read."""
    try:
        return read()
    except (ValueError, OverflowError) as error:
        App.Console.PrintLog("FreeCAD DXF: %s\n" % error)
        return default


def _entities(tags):
    """The entities of a section or block, the vertices and attributes that follow one put in its rows."""
    out, cur = [], []
    for tag in list(tags) + [(0, "")]:
        if tag[0] == 0 and cur:
            entity = _Entity(cur)
            cur = []
            if entity.kind in ("VERTEX", "ATTRIB") and out:
                out[-1].rows.append(entity)
            elif entity.kind != "SEQEND":
                out.append(entity)
        if tag[0] == 0 or cur:
            cur.append(tag)
    return out


def _blocks(tags):
    """{block name: (header entity, entities)}"""
    out, cur = {}, []
    for tag in tags:
        if tag == (0, "BLOCK"):
            cur = []
        if tag == (0, "ENDBLK") and cur:
            entities = _entities(cur)
            out[entities[0].text(2)] = (entities[0], entities[1:])
            cur = []
        elif tag == (0, "BLOCK") or cur:
            cur.append(tag)
    return out


def _frame(entity):
    """The matrix from an entity's own coordinates to the file's (DXF's arbitrary axis rule), None when they are the same."""
    n = entity.point(210, (0.0, 0.0, 1.0))
    if n.Length < SMALL or (abs(n.x) < 1e-12 and abs(n.y) < 1e-12 and n.z > 0):
        return None
    n.normalize()
    x = (V(0, 1, 0) if abs(n.x) < 1 / 64 and abs(n.y) < 1 / 64 else V(0, 0, 1)).cross(n).normalize()
    y = n.cross(x)
    return App.Matrix(x.x, y.x, n.x, 0, x.y, y.y, n.y, 0, x.z, y.z, n.z, 0, 0, 0, 0, 1)


def _conic(centre, u, w, t0, t1):
    """The edge centre + cos t u + sin t w for t from t0 up to t1: a circle, an ellipse or an arc of one. u and w need
    not be at right angles (an ellipse in a block with two scales)."""
    while t1 <= t0 + 1e-12:
        t1 += 2 * math.pi
    turn = 0.5 * math.atan2(2 * u.dot(w), u.dot(u) - w.dot(w)) if abs(u.dot(w)) > 1e-12 * u.Length * w.Length else 0.0
    a, b = u * math.cos(turn) + w * math.sin(turn), w * math.cos(turn) - u * math.sin(turn)
    if a.Length < b.Length:
        a, b, turn = b, -a, turn + math.pi / 2
    if b.Length < SMALL:
        return None                     # seen from the side: nothing flat
    if a.Length - b.Length < 1e-9 * a.Length:
        curve = Part.Circle(centre, a.cross(b), a.Length)
    else:
        curve = Part.Ellipse(centre + a, centre + b, centre)
    if t1 - t0 >= 2 * math.pi - 1e-9:
        return curve.toShape()
    if curve.TypeId == "Part::GeomEllipse":
        return Part.ArcOfEllipse(curve, t0 - turn, t1 - turn).toShape()
    first, last = [curve.parameter(centre + u * math.cos(t) + w * math.sin(t)) for t in (t0, t1)]
    return Part.ArcOfCircle(curve, first, last if last > first + 1e-12 else last + 2 * math.pi).toShape()


# ---------------------------------------------------------------- the file as (group code, text) and its sections
BINARY = b"AutoCAD Binary DXF\r\n\x1a\x00"
NUMBERS = (("d", 10, 59), ("h", 60, 79), ("i", 90, 99), ("d", 110, 149), ("q", 160, 169), ("h", 170, 179), ("d", 210, 239),
           ("h", 270, 289), ("B", 290, 299), ("h", 370, 389), ("h", 400, 409), ("i", 420, 429), ("i", 440, 459),
           ("d", 460, 469), ("d", 1010, 1059), ("h", 1060, 1070), ("i", 1071, 1071))
BYTES = set(range(310, 320)) | {1004}


def _codepage(raw):
    """The encoding of a file older than AutoCAD 2007, as $DWGCODEPAGE names it (ANSI_936, ANSI_1251, DOS850 ...)."""
    said = re.search(rb"\$DWGCODEPAGE\s+3\s+(?:ANSI_|DOS)(\d+)", raw[:200000], re.I)
    try:
        return codecs.lookup("cp" + said.group(1).decode()).name if said else "cp1252"
    except LookupError:
        return "cp1252"


def _decode(raw, page="cp1252"):
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode(page, "replace")


def _binary_tags(raw):
    """AutoCAD's binary DXF. Up to R12 a group code is one byte, later two."""
    kinds = {code: struct.Struct("<" + kind) for kind, first, last in NUMBERS for code in range(first, last + 1)}
    at, out = len(BINARY), []
    wide = raw[at + 1:at + 2] == b"\0"
    while at < len(raw):
        if wide:
            code, at = struct.unpack_from("<H", raw, at)[0], at + 2
        else:
            code, at = raw[at], at + 1
            if code == 255:
                code, at = struct.unpack_from("<H", raw, at)[0], at + 2
        if code in kinds:
            value, at = str(kinds[code].unpack_from(raw, at)[0]), at + kinds[code].size
        elif code in BYTES:
            value, at = "", at + 1 + raw[at]
        else:
            end = raw.index(b"\0", at)
            value, at = _decode(raw[at:end]), end + 1
        out.append((code, value))
        if (code, value) == (0, "EOF"):
            break
    return out


def _tags(path):
    with open(path, "rb") as f:
        raw = f.read()
    if raw.startswith(BINARY):
        return _binary_tags(raw)
    lines = _decode(raw, _codepage(raw)).replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out = []
    for code, value in zip(lines[0::2], lines[1::2]):
        try:
            out.append((int(code), value.strip()))
        except ValueError:
            continue
    return out


def _sections(tags):
    """{section name: its tags}. A file joined from others has a section more than once: they count together."""
    out, name, wait = {}, None, False
    for code, value in tags:
        if code == 0 and value in ("SECTION", "ENDSEC", "EOF"):
            name, wait = None, value == "SECTION"
            if value == "EOF":
                break
        elif wait:
            name, wait = value, False
            out.setdefault(name, [])
        elif name is not None:
            out[name].append((code, value))
    return out


def _line(a, b):
    return Part.makeLine(a, b) if (a - b).Length > SHORT else None


class Drawing:
    def __init__(self, path):
        from . import drawdxf
        parts = _sections(_tags(path))
        if "ENTITIES" not in parts:
            raise ValueError("no ENTITIES section")
        units = drawdxf.header_vars(parts.get("HEADER", [])).get("$INSUNITS", [])
        self.insunits = int(float(units[0][1])) if units else 0
        self.layers = collections.OrderedDict()         # layer name -> [edges and vertices]
        self.looks = {}                                 # layer name -> [look of each of its shapes], see _look
        self.texts, self.dims = {}, {}                  # layer name -> [Text], [(entity, matrix)]
        self._fills = []                                # corners of the filled areas
        tables = _entities(parts.get("TABLES", []))
        self._ltypes = {t.text(2).upper(): _sound(lambda: _style([float(v) for k, v in t.tags if k == 49]), 1)
                        for t in tables if t.kind == "LTYPE"}
        self._layers = {t.text(2).upper(): t for t in tables if t.kind == "LAYER"}
        self._factors = {t.text(2).upper(): _sound(lambda: t.num(144, 1.0), 1.0) for t in tables if t.kind == "DIMSTYLE"}
        self._by_block = (1, None, None)                # the look of the insert whose block is being read
        self.left_out = collections.Counter()           # "note" -> how many
        self._blocks = _blocks(parts.get("BLOCKS", []))
        self._capitals = {name.upper(): name for name in self._blocks}
        self._inside = []                               # the blocks being read, for a file that refers to itself
        entities = _entities(parts["ENTITIES"])
        model = [e for e in entities if e.whole(67) != 1]
        size = App.Matrix()
        scale = UNIT_MM.get(self.insunits, 1.0)
        size.scale(scale, scale, scale)
        for entity in model or entities:                # a file with nothing but a sheet: the sheet
            self._read(entity, size, None)

    def _skip(self, kind, count=1):
        if kind not in QUIET:
            self.left_out[WORDS.get(kind, kind.lower())] += count

    def _look(self, entity, layer):
        """(line style 1 to 5, thickness in mm or None, (r, g, b) or None for black) an entity on layer is drawn with."""
        from . import drawdxf
        of = self._layers.get(layer.upper()) or _Entity([(0, "LAYER")])
        name = entity.text(6, "BYLAYER").upper()
        style = self._by_block[0] if name == "BYBLOCK" else self._ltypes.get(of.text(6).upper() if name == "BYLAYER" else name, 1)
        weight = entity.whole(370, -1)
        weight = of.whole(370, -3) if weight == -1 else weight
        weight = self._by_block[1] if weight == -2 else weight / 100.0 if weight >= 0 else None
        index = entity.whole(62, 256)
        if index == 0 and entity.text(420, None) is None:
            return style, weight, self._by_block[2]
        by = of if index == 256 and entity.text(420, None) is None else entity
        if by.text(420, None) is not None:
            true = by.whole(420)
            colour = tuple((true >> shift & 255) / 255.0 for shift in (16, 8, 0))
        else:
            colour = drawdxf.palette().get(abs(by.whole(62, 7)))
        return style, weight, None if colour is None or max(colour) < 0.02 or min(colour) > 0.98 else colour

    def _text(self, entity, place, layer):
        """Keeps a TEXT, MTEXT or ATTRIB for a new drawing."""
        lines = plain("".join(v for k, v in entity.tags if k == 3 and entity.kind == "MTEXT") + entity.text(1))
        if not "".join(lines).strip() or entity.whole(70) & 1 and entity.kind == "ATTRIB":
            return
        point, along, height = entity.point(10), None, entity.num(40, 2.5)
        if entity.kind == "MTEXT":
            corner = entity.whole(71, 1) - 1
            across, up = corner % 3 - 1, ("top", "middle", "bottom")[min(corner // 3, 2)]
            along = entity.point(11) if entity.text(11, None) is not None else None
        else:
            j, k = entity.whole(72), entity.whole(74 if entity.kind == "ATTRIB" else 73)
            across, up = {1: 0, 4: 0, 2: 1}.get(j, -1), "middle" if j == 4 else ("base", "bottom", "middle", "top")[k % 4]
            if (j or k) and j not in (3, 5):
                point = entity.point(11)
        if along is None or along.Length < SMALL:
            a = math.radians(entity.num(50))
            along = V(math.cos(a), math.sin(a), 0)
        frame = _frame(entity) if entity.kind != "MTEXT" else None
        self.texts.setdefault(layer, []).append(Text(lines, point, along.normalize(), height, across, up,
                                                     place.multiply(frame) if frame is not None else App.Matrix(place),
                                                     entity.num(41) if entity.kind == "MTEXT" else 0.0))

    def dimension_factor(self, entity):
        """What a dimension's style multiplies its measure by."""
        return self._factors.get(entity.text(3).upper(), 1.0) or 1.0

    def picture(self, entity, place):
        """(edges, corners of filled areas, texts) of the block that shows a dimension."""
        kept = self.layers, self.looks, self.texts, self.dims, self.left_out, self._fills
        self.layers, self.looks, self.texts, self.dims, self.left_out, self._fills = {}, {}, {}, {}, collections.Counter(), []
        try:
            block = self._blocks.get(entity.text(2)) or self._blocks.get(self._capitals.get(entity.text(2).upper()))
            for sub in block[1] if block else ():
                if sub.text(8).upper() != "DEFPOINTS" and sub.kind != "POINT":
                    self._read(sub, place, "0")
            return ([s for shapes in self.layers.values() for s in shapes if s.ShapeType == "Edge"], self._fills,
                    [t for texts in self.texts.values() for t in texts])
        finally:
            self.layers, self.looks, self.texts, self.dims, self.left_out, self._fills = kept

    def _read(self, entity, place, layer):
        """Adds one entity. layer: that of the block's insert, which entities on layer 0 take."""
        if entity.whole(60) == 1:
            return                      # invisible
        own = entity.text(8, "0") or "0"
        name = layer if layer is not None and own == "0" else own
        if entity.kind == "INSERT":
            self._insert(entity, place, name)
            return
        try:
            shapes = getattr(self, "_" + entity.kind.lower())(entity, place) if entity.kind in READ else None
        except Exception as error:
            App.Console.PrintLog("FreeCAD DXF: %s not read: %s\n" % (entity.kind, error))
            shapes = None
        if shapes is None:
            self._skip(entity.kind)
            if entity.kind in ("TEXT", "MTEXT"):
                _sound(lambda: self._text(entity, place, name), None)
            elif entity.kind == "DIMENSION":
                self.dims.setdefault(name, []).append((entity, App.Matrix(place)))
            elif entity.kind in ("SOLID", "TRACE"):
                self._fills.append(_sound(lambda: [place.multVec(entity.point(code)) for code in (10, 11, 13, 12)
                                                   if entity.text(code, None)], []))
        else:
            shapes = [s for s in shapes if s is not None]
            self.layers.setdefault(name, []).extend(shapes)
            look = _sound(lambda: self._look(entity, name), (1, None, None))
            self.looks.setdefault(name, []).extend([look] * len(shapes))

    def _insert(self, entity, place, layer):
        called = entity.text(2)
        if called not in self._blocks:                  # capitals and small letters are the same in a block's name
            called = self._capitals.get(called.upper())
        block = self._blocks.get(called)
        if entity.rows:
            self._skip("ATTRIB", len(entity.rows))
            for row in entity.rows:
                if row.whole(60) != 1:
                    _sound(lambda: self._text(row, place, row.text(8, "0") if row.text(8, "0") != "0" else layer), None)
        if block is None or called in self._inside:
            self.left_out["missing block"] += 1
            return
        header, entities = block
        if not entities and header.whole(70) & 4:
            self.left_out["outside drawing"] += 1
            return
        base, spot = header.point(10), entity.point(10)
        scale = [entity.num(code, 1.0) or 1.0 for code in (41, 42, 43)]
        frame = _frame(entity)
        self._inside.append(called)
        outer, self._by_block = self._by_block, _sound(lambda: self._look(entity, layer), (1, None, None))
        for column in range(max(1, entity.whole(70, 1))):
            for row in range(max(1, entity.whole(71, 1))):
                m = App.Matrix()
                m.move(-base)
                m.scale(*scale)
                m.move(V(column * entity.num(44), row * entity.num(45), 0))
                m.rotateZ(math.radians(entity.num(50)))
                m.move(spot)
                if frame is not None:
                    m = frame.multiply(m)
                m = place.multiply(m)
                for sub in entities:
                    self._read(sub, m, layer)
        self._inside.pop()
        self._by_block = outer

    # each of these gives the shapes of one entity, or None when it is not read
    def _line(self, e, m):
        return [_line(m.multVec(e.point(10)), m.multVec(e.point(11)))]

    def _point(self, e, m):
        return [Part.Vertex(m.multVec(e.point(10)))]

    def _round(self, e, m, t0, t1):
        frame = _frame(e)
        m = m.multiply(frame) if frame is not None else m
        centre, r = e.point(10), e.num(40)
        o = m.multVec(centre)
        return [_conic(o, m.multVec(centre + V(r, 0, 0)) - o, m.multVec(centre + V(0, r, 0)) - o, t0, t1)]

    def _circle(self, e, m):
        return self._round(e, m, 0.0, 2 * math.pi)

    def _arc(self, e, m):
        return self._round(e, m, math.radians(e.num(50)), math.radians(e.num(51, 360.0)))

    def _ellipse(self, e, m):
        n = e.point(210, (0.0, 0.0, 1.0)).normalize()
        centre, major = e.point(10), e.point(11)
        minor = n.cross(major) * e.num(40, 1.0)
        o = m.multVec(centre)
        return [_conic(o, m.multVec(centre + major) - o, m.multVec(centre + minor) - o, e.num(41), e.num(42, 2 * math.pi))]

    def _chain(self, corners, closed, m):
        """A polyline: corners as (point, bulge)."""
        out = []
        for (a, bulge), (b, _next) in zip(corners, corners[1:] + (corners[:1] if closed else [])):
            across = b - a
            if across.Length <= SMALL:
                continue
            if abs(bulge) < 1e-9:
                out.append(_line(m.multVec(a), m.multVec(b)))
                continue
            left = V(-across.y, across.x, 0)
            centre = (a + b) * 0.5 + left * ((1 - bulge * bulge) / (4 * bulge))
            start, end = (a, b) if bulge > 0 else (b, a)        # counter-clockwise from start to end
            u = start - centre
            t1 = math.atan2(u.cross(end - centre).z, u.dot(end - centre))
            o = m.multVec(centre)
            out.append(_conic(o, m.multVec(start) - o, m.multVec(centre + V(-u.y, u.x, 0)) - o, 0.0, t1))
        return out

    def _lwpolyline(self, e, m):
        corners, z = [], e.num(38)
        for code, value in e.tags:
            if code == 10:
                corners.append([V(float(value), 0, z), 0.0])
            elif code == 20 and corners:
                corners[-1][0].y = float(value)
            elif code == 42 and corners:
                corners[-1][1] = float(value)
        frame = _frame(e)
        return self._chain(corners, e.whole(70) & 1, m.multiply(frame) if frame is not None else m)

    def _polyline(self, e, m):
        flags = e.whole(70)
        if flags & (16 | 64):
            return None                 # a mesh of faces
        rows = [v for v in e.rows if not v.whole(70) & 16]      # not the frame of a smoothed one
        if flags & 8:
            return self._chain([(v.point(10), 0.0) for v in rows], flags & 1, m)
        z, frame = e.num(30), _frame(e)
        return self._chain([(V(v.num(10), v.num(20), z), v.num(42)) for v in rows], flags & 1,
                           m.multiply(frame) if frame is not None else m)

    def _spline(self, e, m):
        degree, poles = e.whole(71, 3), [m.multVec(p) for p in e.points(10)]
        curve = Part.BSplineCurve()
        if len(poles) < 2:
            fit = [m.multVec(p) for p in e.points(11)]
            fit = [p for i, p in enumerate(fit) if i == 0 or (p - fit[i - 1]).Length > SMALL]
            if len(fit) < 2:
                return None
            if len(fit) == 2:
                return [_line(*fit)]
            if (fit[0] - fit[-1]).Length <= SMALL and e.whole(70) & 1:
                curve.interpolate(fit[:-1], PeriodicFlag=True)
            else:
                curve.interpolate(fit)
            return [curve.toShape()]
        knots, mults = [], []
        for k in [float(v) for c, v in e.tags if c == 40]:
            if knots and abs(k - knots[-1]) <= 1e-9 * max(1.0, abs(k)):
                mults[-1] += 1
            else:
                knots.append(k)
                mults.append(1)
        weights = [float(v) for c, v in e.tags if c == 41]
        curve.buildFromPolesMultsKnots(poles, mults, knots, False, degree, weights if len(weights) == len(poles) else None)
        return [curve.toShape()]


READ = ("LINE", "POINT", "CIRCLE", "ARC", "ELLIPSE", "LWPOLYLINE", "POLYLINE", "SPLINE")


def left_out_text(left_out):
    """"12 notes, 4 dimensions and 1 hatch", or ""."""
    rows = ["%d %s" % (n, word if n == 1 else word[:-2] + "ies" if word.endswith("dy") else word + ("es" if word.endswith("ch") else "s"))
            for word, n in sorted(left_out.items(), key=lambda row: -row[1])]
    return rows[0] if len(rows) == 1 else ", ".join(rows[:-1]) + " and " + rows[-1] if rows else ""
