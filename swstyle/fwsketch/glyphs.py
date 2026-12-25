# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' relation glyphs and clashing-dimension colours on stock FreeCAD (packages 26, 29, 34).

- Relation glyphs are squares with the relation's symbol, as SolidWorks draws them, in place of
  FreeCAD's icons. Stock FreeCAD draws a glyph from its pixmap cache under the key type + size
  ("Constraint_Horizontal15") and fills its shape with the glyph colour, so one colour shows: the
  square is solid and the symbol is cut out of it. install() puts those squares in the cache
  before FreeCAD draws a glyph (Gui.addIcon); a key FreeCAD has drawn already stays FreeCAD's.
  Parameter Mod/Sketcher/General SolidWorksGlyphs (default true) turns it off.
- The dimensions and glyphs of clashing relations take the over-defined colours (yellow "Item
  Conflicts", red "Item is Unsolvable", scene.conflict_color / unsolvable_color): paint() sets them
  in FreeCAD's constraint nodes after each redraw (overdefined.Overlay.refresh calls it), and again
  after FreeCAD repaints them on a preselection or selection change.
"""

_FW_SEEN = set()


def _startq():
    """startq-1217: the add-on's one queue for delayed calls (one timer, not one per call)."""
    from .. import startq
    return startq


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

import time

import FreeCAD as App
import FreeCADGui as Gui

from . import glyphrows, trace

try:
    from PySide import QtCore, QtGui, QtWidgets
except ImportError:  # pragma: no cover
    from PySide6 import QtCore, QtGui, QtWidgets

GENERAL = "User parameter:BaseApp/Preferences/Mod/Sketcher/General"
VIEW = "User parameter:BaseApp/Preferences/Mod/Sketcher/View"

# The glyph types FreeCAD draws (EditModeConstraintCoinManager::iconTypeFromConstraint)
TYPES = ("Constraint_Horizontal", "Constraint_Vertical", "Constraint_PointOnObject", "Constraint_Tangent",
         "Constraint_Parallel", "Constraint_Perpendicular", "Constraint_EqualLength", "Constraint_Symmetric",
         "Constraint_Block")
LABEL_INDEX = 0                     # the SoDatumLabel of a dimension in its constraint's separator
ICON_INDEXES = (2, 5)               # the SoImage of a glyph (and of the second one)


def wanted():
    return App.ParamGet(GENERAL).GetBool("SolidWorksGlyphs", True)


def icon_size():
    """FreeCAD's glyph size: Mod/Sketcher/View ConstraintSymbolSize, else the application font's
    height in pixels (ViewProviderSketch::defaultApplicationFontSizePixels)."""
    size = App.ParamGet(VIEW).GetInt("ConstraintSymbolSize", 0)
    if size > 0:
        return size
    return int(QtGui.QFontMetricsF(QtWidgets.QApplication.font()).height())


def max_dpr():
    """BitmapFactory's getMaximumDPR: the cached pixmap holds size times this many pixels."""
    try:
        return max(s.devicePixelRatio() for s in QtGui.QGuiApplication.screens()) or 1.0
    except ValueError:
        return 1.0


def _symbol(p, type_, u):
    """The symbol on a 16-unit square, as the FreeWorks C++ glyphs (package 29)."""
    def line(x1, y1, x2, y2):
        p.drawLine(QtCore.QPointF(x1 * u, y1 * u), QtCore.QPointF(x2 * u, y2 * u))
    if type_ == "Constraint_Horizontal":
        line(3, 7.5, 13, 7.5)
    elif type_ == "Constraint_Vertical":
        line(7.5, 3, 7.5, 13)
    elif type_ == "Constraint_Parallel":
        line(3, 11, 9, 3)
        line(7, 13, 13, 5)
    elif type_ == "Constraint_Perpendicular":
        line(8, 3, 8, 12.5)
        line(3, 12.5, 13, 12.5)
    elif type_ == "Constraint_Tangent":
        p.drawEllipse(QtCore.QRectF(4 * u, 6 * u, 8 * u, 8 * u))
        line(2, 5.3, 14, 5.3)
    elif type_ == "Constraint_EqualLength":
        line(3, 6, 13, 6)
        line(3, 10, 13, 10)
    elif type_ == "Constraint_PointOnObject":
        p.drawEllipse(QtCore.QRectF(3 * u, 3 * u, 7 * u, 7 * u))
        p.drawEllipse(QtCore.QRectF(6 * u, 6 * u, 7 * u, 7 * u))
    elif type_ == "Constraint_Symmetric":
        line(8, 2.5, 8, 13.5)
        p.setBrush(QtGui.QColor(0, 0, 0))
        for pts in (((2, 5), (6, 8), (2, 11)), ((14, 5), (10, 8), (14, 11))):
            p.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(x * u, y * u) for x, y in pts]))
        p.setBrush(QtCore.Qt.NoBrush)
    elif type_ == "Constraint_Block":
        p.drawRect(QtCore.QRectF(4 * u, 7 * u, 8 * u, 6 * u))
        p.drawArc(QtCore.QRectF(5.5 * u, 3 * u, 5 * u, 7 * u), 0, 180 * 16)
    elif type_ == "SW_Collinear":
        line(1.5, 14.5, 6.5, 9.5)
        line(9.5, 6.5, 14.5, 1.5)
    elif type_ == "SW_EqualCurvature":
        # fix316: a quarter arc running into a flatter curve, two bars under it (FreeWorks' own art)
        p.drawArc(QtCore.QRectF(2 * u, 2.5 * u, 9 * u, 9 * u), 90 * 16, 90 * 16)
        path = QtGui.QPainterPath(QtCore.QPointF(6.5 * u, 2.5 * u))
        path.cubicTo(QtCore.QPointF(10 * u, 2.5 * u), QtCore.QPointF(12.5 * u, 4 * u), QtCore.QPointF(14.5 * u, 7.5 * u))
        p.drawPath(path)
        line(5, 10.5, 12, 10.5)
        line(5, 13.5, 12, 13.5)
    elif type_ == "SW_Patterned":
        for x, y in ((2.5, 9.5), (6, 6), (9.5, 2.5)):
            p.drawRect(QtCore.QRectF(x * u, y * u, 4 * u, 4 * u))
    elif type_ == "SW_Midpoint":
        line(1.5, 14.5, 6, 10)
        line(10, 6, 14.5, 1.5)
        p.drawRect(QtCore.QRectF(6 * u, 6 * u, 4 * u, 4 * u))
    else:
        return False
    return True


def glyph(type_, side):
    """A black square of side pixels with the symbol cut out (FreeCAD fills it with the glyph
    colour); None for a type with no symbol here."""
    image = QtGui.QImage(side, side, QtGui.QImage.Format_ARGB32_Premultiplied)
    image.fill(QtGui.QColor(0, 0, 0))
    p = QtGui.QPainter(image)
    p.setRenderHint(QtGui.QPainter.Antialiasing, False)
    u = side / 16.0
    pen = QtGui.QPen(QtGui.QColor(0, 0, 0), max(1.0, 1.4 * u), QtCore.Qt.SolidLine, QtCore.Qt.FlatCap,
                     QtCore.Qt.MiterJoin)
    p.setPen(pen)
    p.setCompositionMode(QtGui.QPainter.CompositionMode_Clear)
    known = _symbol(p, type_, u)
    p.end()
    return image if known else None


def _png(image):
    data = QtCore.QByteArray()
    buf = QtCore.QBuffer(data)
    buf.open(QtCore.QIODevice.WriteOnly)
    image.save(buf, "PNG")
    buf.close()
    return bytes(data)


installed = []   # the cache keys this session filled, for tests


SIZES = range(8, 49)   # every size the glyph size setting is likely to take, and the font's


def install(sizes=None):
    """Fills FreeCAD's glyph cache with the squares for the glyph sizes; True when all are ours."""
    if not wanted():
        return False
    if sizes is None:
        # the size in use now; the other sizes a moment after the start (369 squares drawn at
        # start were 67 ms of it), before anyone can change the glyph size and open a sketch
        now = icon_size()
        try:
            from PySide import QtCore as _qc
            _startq().later(4000, lambda: install(sorted(set(SIZES) | {icon_size()})))
            sizes = [now]
        except Exception:
            sizes = sorted(set(SIZES) | {now})
    dpr = max_dpr()
    ours = True
    for size in sizes:
        side = max(4, int(round(size * dpr)))
        for type_ in TYPES:
            key = "%s%d" % (type_, size)
            if key in installed:
                continue
            try:
                Gui.addIcon(key, _png(glyph(type_, side)), "PNG")
                installed.append(key)
            except AssertionError:
                ours = False          # FreeCAD drew this one first
            except Exception:
                ours = False
    return ours


# --- clashing relations ----------------------------------------------------------------------
def _constraint_group(view):
    return glyphrows.find(view)[1]


def _rgb(c):
    return tuple(round(v * 255) for v in c)


def _set_label(node, colour):
    try:
        if node.getTypeId().getName() != "SoDatumLabel":
            return False
        node.set("textColor %f %f %f" % colour)
        return True
    except Exception:
        return False


_whole = {}      # the text _one_click() left in a glyph's SoInfo: FreeCAD's own text


def _text(info):
    value = info.string.getValue()
    return getattr(value, "getString", lambda: str(value))()


def _ids(info):
    """The 0-based constraint indexes a glyph stands for (its SoInfo: "7" or "5,7" when grouped)."""
    import re
    try:
        text = _text(info)
        return {int(x) for x in re.findall(r"\d+", _whole.get(text, text))}
    except Exception:
        return set()


def _one_click(info):
    """FreeCAD finds a relation of a glyph that stands for several by the text "5,7" in its SoInfo: it kept the places of the
    squares and of the names under it. With the names gone those places still took the click, far beside the glyph. Under a
    text it does not know FreeCAD takes what the pointer is really on. That text is the first number with zeros in front;
    _ids() still finds all of them. A glyph for one relation gets it too: it tells that FreeCAD has not drawn it again."""
    text = _text(info)
    if text in _whole or not text:
        return
    first = text.split(",")[0]
    mine = "0" + first
    while _whole.get(mine, text) != text:
        mine = "0" + mine
        if len(mine) > 60:              # a long session: the old ones are not in the sketch any more
            for old in [k for k in _whole if k.lstrip("0") == first.lstrip("0")]:
                del _whole[old]
            mine = "0" + first
    _whole[mine] = text
    info.string.setValue(mine)


stacks = []      # (separator, SoImage, SoInfo) of the glyphs with several squares, the last paint_named()
marked = []      # (SoImage, SoInfo) of the other glyphs with a name


def _keep(rows, new):
    """rows (stacks or marked) becomes new; FreeCAD may let go of a node while it is in the list."""
    for row in new:
        for node in row:
            node.ref()
    old, rows[:] = rows[:], new
    for row in old:
        for node in row:
            node.unref()


def _blank(node):
    """FreeCAD has put this glyph on another relation's: its own image is empty, the SoInfo beside it still has the old text."""
    try:
        return bool(node.image.isDefault())
    except AttributeError:          # a dimension's
        return False


def drawn_again():
    """FreeCAD has drawn the glyphs since the last paint_named(), names and all: it does so without a word too."""
    rows = marked or stacks
    return any(_blank(rows[k][-2]) or _text(rows[k][-1]) not in _whole for k in {0, len(rows) - 1} if rows)


def aim(view, pos):
    """pos (a point in the 3D view, as Qt counts) on a glyph with several squares: FreeCAD finds the square by its own text,
    see _one_click()."""
    if not stacks:
        return
    from pivy import coin
    region = view.getViewer().getSoRenderManager().getViewportRegion()
    height = region.getWindowSize()[1]
    ratio = view.graphicsView().viewport().devicePixelRatioF()
    group = coin.SoSearchAction()
    for sep, image, info in stacks:
        group.reset()
        group.setNode(sep)
        group.setSearchingAll(True)
        group.apply(view.getSceneGraph())
        path = group.getPath()
        if path is None:
            continue
        place = coin.SoGetMatrixAction(region)
        place.apply(path)
        # the glyph alone, where it is
        root = coin.SoSeparator()
        root.ref()
        move = coin.SoMatrixTransform()
        move.matrix.setValue(place.getMatrix())
        for node in (view.getCameraNode(), move, sep):
            root.addChild(node)
        ray = coin.SoRayPickAction(region)
        ray.setPoint(coin.SbVec2s(int(pos.x() * ratio), int(height - 1 - pos.y() * ratio)))
        ray.setRadius(2.0)
        ray.apply(root)
        hit = ray.getPickedPoint()
        on = hit is not None and hit.getPath().getTail() == image
        del hit, ray, place, path
        root.unref()
        if on:
            text = _text(info)
            info.string.setValue(_whole.get(text, text))
        else:
            _one_click(info)


def _set_icon(node, colour):
    """Recolours FreeCAD's glyph image (the square, and any number beside it) in the clash
    colour, keeping its shape. Pivy cannot hand the image over as bytes, so it goes through the
    field's text form: "w h nc" and one 0xRRGGBBAA per pixel."""
    from pivy import coin
    try:
        if not node.isOfType(coin.SoImage.getClassTypeId()):
            return False
        text = node.image.get()
        parts = getattr(text, "getString", lambda: str(text))().split()
        w, h, nc = int(parts[0]), int(parts[1]), int(parts[2])
        if nc != 4 or len(parts) < 3 + w * h:
            return False
        r, g, b = _rgb(colour)
        rgb = (r << 24) | (g << 16) | (b << 8)
        out = []
        for x in parts[3:3 + w * h]:
            v = int(x, 16)
            if v == MARK:
                out.append("0x%08x" % MARK)      # SolidWorks' black symbol stays black
            else:
                out.append("0x%08x" % (rgb | (v & 0xFF)) if v & 0xFF else "0x00000000")
        node.image.set("%d %d %d %s" % (w, h, nc, " ".join(out)))
        return True
    except Exception:
        return False


painted = {}     # constraint index: "label" / "icon", the last paint(), for tests
collinear = []   # constraint indexes whose glyph became SolidWorks' Collinear, the last paint()


def _collinear_ids(sketch):
    """Tangent relations between two lines: FreeCAD's Collinear (SolidWorks shows its own glyph)."""
    out = set()
    try:
        geos = sketch.Geometry
        for i, c in enumerate(sketch.Constraints):
            if c.Type != "Tangent" or c.Second is None or c.Second < 0:
                continue
            a, b = c.First, c.Second
            if 0 <= a < len(geos) and 0 <= b < len(geos) and \
                    type(geos[a]).__name__ == "LineSegment" and type(geos[b]).__name__ == "LineSegment":
                out.add(i)
    except Exception as _fw_err:
        _fw_log("fwsketch/glyphs.py:257", _fw_err)
    return out


def _pixels(node):
    """(w, h, [0xRRGGBBAA]) of a glyph's image, None for any other node. The rows run bottom up."""
    from pivy import coin
    if not node.isOfType(coin.SoImage.getClassTypeId()):
        return None
    text = node.image.get()
    parts = getattr(text, "getString", lambda: str(text))().split()
    w, h, nc = int(parts[0]), int(parts[1]), int(parts[2])
    return (w, h, [int(x, 16) for x in parts[3:3 + w * h]]) if nc == 4 and len(parts) >= 3 + w * h else None


def _squares(px, w, h):
    """(side, [first row]) of the squares in a glyph image. FreeCAD stacks the glyphs of the relations at one entity, one
    square for each type, the names of all of them to the right."""
    runs = []
    for r in range(h):
        if px[r * w] & 0xFF:                    # column 0 of a square is filled
            if runs and runs[-1][0] + runs[-1][1] == r:
                runs[-1][1] += 1
            else:
                runs.append([r, 1])
    if not runs:
        return 0, []
    first = px[runs[0][0] * w:(runs[0][0] + 1) * w]          # a square's outermost row is filled, a gap before the names
    side = next((x for x, v in enumerate(first) if not v & 0xFF), w)
    if any(n % side for _r, n in runs):
        # a name whose first letter touches the square ("a_name"): with names each square has a line of its own
        side = min(n for _r, n in runs)
        if side > w or any(n % side for _r, n in runs) or not all(v & 0xFF for v in first[:side]):
            return 0, []
    return side, [r + k for r, n in runs for k in range(0, n, side)]


def _mask(px, w, r0, side):
    """The filled pixels of a square, top row first. A symbol already drawn black is not one of them."""
    return [px[(r0 + side - 1 - y) * w + x] & 0xFF != 0 and px[(r0 + side - 1 - y) * w + x] != MARK
            for y in range(side) for x in range(side)]


_filled_cache = {}


def _filled(type_, side):
    """_mask of the symbol of a glyph type."""
    if (type_, side) not in _filled_cache:
        image = glyph(type_, side)
        _filled_cache[type_, side] = [QtGui.QColor.fromRgba(image.pixel(x, y)).alpha() != 0
                                      for y in range(side) for x in range(side)]
    return _filled_cache[type_, side]


def _swap_stacked(node, type_, was):
    """As _swap_square, for the square with the symbol of the glyph type was among several."""
    try:
        w, h, px = _pixels(node) or (0, 0, ())
        side, rows = _squares(px, w, h)
        masks = {r: _mask(px, w, r, side) for r in rows}
        old, new = (_filled(was, side), _filled(type_, side)) if side else (None, None)
        r0 = next((r for r in rows if masks[r] == old), None)
        if r0 is None:
            return new in masks.values()            # swapped by an earlier pass
        colour = px[r0 * w] & 0xFFFFFF00
        for n, on in enumerate(new):
            px[(r0 + side - 1 - n // side) * w + n % side] = (colour | 0xFF) if on else 0
        node.image.set("%d %d 4 %s" % (w, h, " ".join("0x%08x" % v for v in px)))
        return True
    except Exception as _fw_err:
        _fw_log("fwsketch/glyphs.py:_swap_stacked", _fw_err)
        return False


def _drop_names(node, info=None):
    """The squares alone, without the names FreeCAD writes beside them. Returns how many squares, 0 for no glyph."""
    try:
        w, h, px = _pixels(node) or (0, 0, ())
        side, rows = _squares(px, w, h)
        if not side:
            return 0
        if w > side:
            node.image.set("%d %d 4 %s" % (side, h, " ".join("0x%08x" % px[r * w + x] for r in range(h) for x in range(side))))
        if info is not None:
            _one_click(info)
        return len(rows)
    except Exception as _fw_err:
        _fw_log("fwsketch/glyphs.py:_drop_names", _fw_err)
        return 0


def _nodes_of(group, sketch, ids):
    """[(constraint index, glyph image node, the relations it stands for)] of every glyph that stands for one of ids. FreeCAD
    draws a stack at one of its relations and leaves the others blank: that one may be none of ids."""
    count, constraints = group.getNumChildren(), sketch.Constraints
    out, seen = [], set()

    def look(i):
        """False when a glyph of the relation is drawn elsewhere."""
        sep, all_here = group.getChild(i), True
        n = sep.getNumChildren()
        for k in ICON_INDEXES:
            mine = _ids(sep.getChild(k + 1)) if n > k + 1 and not _blank(sep.getChild(k)) else set()
            if mine & ids:
                out.append((i, sep.getChild(k), mine))
                seen.update(mine)
            all_here = all_here and (n <= k + 1 or bool(mine))
        return all_here
    elsewhere = [i for i in sorted(ids) if 0 <= i < min(count, len(constraints)) and not look(i)]
    if any(constraints[i].Type in _GLYPHS and not constraints[i].InVirtualSpace and
           (i not in seen or constraints[i].Type in _TWO_GLYPHS) for i in elsewhere):
        for i in range(min(count, len(constraints))):
            if i not in ids and constraints[i].Type in _GLYPHS:
                look(i)
    return out


_TWO_GLYPHS = ("Equal", "Parallel")
_GLYPHS = _TWO_GLYPHS + ("Horizontal", "Vertical", "PointOnObject", "Tangent", "Perpendicular", "Symmetric", "Block")


def _swap_square(node, type_):
    """Redraws the square of FreeCAD's glyph image with another symbol, in the square's colour;
    the number beside it stays. The image's rows run bottom up."""
    from pivy import coin
    try:
        if not node.isOfType(coin.SoImage.getClassTypeId()):
            return False
        text = node.image.get()
        parts = getattr(text, "getString", lambda: str(text))().split()
        w, h, nc = int(parts[0]), int(parts[1]), int(parts[2])
        if nc != 4 or len(parts) < 3 + w * h:
            return False
        px = [int(x, 16) for x in parts[3:3 + w * h]]
        rows = [r for r in range(h) if px[r * w] & 0xFF]          # the square's rows: column 0 is filled
        if not rows:
            return False
        r0, side = rows[0], len(rows)
        if side > w or rows != list(range(r0, r0 + side)):
            return False
        colour = px[r0 * w] & 0xFFFFFF00
        image = glyph(type_, side)
        if image is None:
            return False
        for j in range(side):
            y = side - 1 - j                                       # QImage rows run top down
            for x in range(side):
                a = QtGui.QColor.fromRgba(image.pixel(x, y)).alpha()
                px[(r0 + j) * w + x] = (colour | 0xFF) if a else 0
        node.image.set("%d %d %d %s" % (w, h, nc, " ".join("0x%08x" % v for v in px)))
        return True
    except Exception:
        return False


MARK = 0x000000FF       # SolidWorks draws the relation's symbol as a solid black mark on the square
MAX_MARKED = 400        # glyph images filled per redraw at most (big sketches keep FreeCAD's speed)
_marked_cache = {}      # FreeCAD's image text -> the same image with its symbol filled


def _fill_mark(node):
    """FreeCAD fills a glyph's shape with one colour, so the symbol shows as a hole in the square.
    SolidWorks draws it black: the holes inside the square become black (the number beside a grouped
    glyph stays as it is). Returns True when the image changed."""
    from pivy import coin
    try:
        if not node.isOfType(coin.SoImage.getClassTypeId()):
            return False
        text = node.image.get()
        text = getattr(text, "getString", lambda: str(text))()
        done = _marked_cache.get(text)
        if done is None:
            if text in _marked_values:
                return False
            parts = text.split()
            w, h, nc = int(parts[0]), int(parts[1]), int(parts[2])
            if nc != 4 or len(parts) < 3 + w * h:
                return False
            px = [int(x, 16) for x in parts[3:3 + w * h]]
            side, firsts = _squares(px, w, h)
            if not side:
                return False
            changed = False
            for j in [j for r0 in firsts for j in range(r0, r0 + side)]:
                base = j * w
                for x in range(side):
                    if not px[base + x] & 0xFF:
                        px[base + x] = MARK
                        changed = True
            if not changed:
                return False
            done = "%d %d %d %s" % (w, h, nc, " ".join("0x%08x" % v for v in px))
            if len(_marked_cache) > 200:
                _marked_cache.clear()
                _marked_values.clear()
            _marked_cache[text] = done
            _marked_values.add(done)
        node.image.set(done)
        return True
    except Exception:
        return False


_marked_values = set()  # images already filled (a second pass leaves them)


def fill_marks(view):
    """Every relation glyph of the sketch being edited with its symbol in black, as SolidWorks."""
    if not wanted():
        return 0
    group = _constraint_group(view)
    if group is None:
        return 0
    n = seen = 0
    for i in range(group.getNumChildren()):
        sep = group.getChild(i)
        try:
            count = sep.getNumChildren()
        except Exception:
            continue
        for k in ICON_INDEXES:
            if count > k:
                node = sep.getChild(k)
                if glyphrows.filled.get(id(node)) == node.getNodeId():
                    continue                # as it was left the last time
                if seen >= MAX_MARKED:
                    return n
                seen += 1
                if _fill_mark(node):
                    n += 1
                glyphrows.filled[id(node)] = node.getNodeId()
    return n


def symmetric_points(sketch):
    """[(constraint index, (geo, pos) of the second point)] for SolidWorks Symmetric relations (two
    points about a line or a point; a line's Midpoint, also a FreeCAD Symmetric, is left out)."""
    out = []
    try:
        from .. import relationspm as RP
        for i, c in enumerate(sketch.Constraints):
            if c.Type != "Symmetric" or c.Second is None or c.Third is None:
                continue
            if RP.relation_name(sketch, c) != "Symmetric":
                continue
            out.append((i, (c.Second, int(c.SecondPos))))
    except Exception as _fw_err:
        _fw_log("fwsketch/glyphs.py:symmetric_points", _fw_err)
    return out


SYMMETRIC_OFFSET = 4    # logical pixels right of and below the point, as pointglyphs.OFFSET


def _ratio(view):
    try:
        return view.graphicsView().viewport().devicePixelRatioF()
    except Exception:
        return 1.0


def _pad(node, n):
    """n see-through pixels left of and above a glyph image (its rows run bottom up), once."""
    try:
        text = node.image.get()
        text = getattr(text, "getString", lambda: str(text))()
        parts = text.split()
        w, h, nc = int(parts[0]), int(parts[1]), int(parts[2])
        if nc != 4 or n <= 0 or w == 0 or len(parts) < 3 + w * h:
            return False
        px = parts[3:3 + w * h]
        if all(int(px[(h - 1) * w + x], 16) & 0xFF == 0 for x in range(w)) and \
                all(int(px[r * w], 16) & 0xFF == 0 for r in range(h)):
            return False              # padded already (its top row and left column are empty)
        W, H = w + n, h + n
        out = []
        for r in range(H):
            if r >= h:
                out.extend(["0x00000000"] * W)          # the rows above (top, as rows run bottom up)
            else:
                out.extend(["0x00000000"] * n + px[r * w:(r + 1) * w])
        node.image.set("%d %d %d %s" % (W, H, nc, " ".join(out)))
        return True
    except Exception:
        return False


def paint_symmetric(view, sketch):
    """SolidWorks draws a Symmetric relation as a glyph square by each of the two points, not
    FreeCAD's two arrowheads with one glyph between them: the arrows go (both ends of the label
    on the first point: nothing to draw) and FreeCAD's glyph (still the one to pick) moves beside the
    first point; pointglyphs draws the second point's square. Returns the constraint indexes."""
    done = []
    if not wanted():
        return done
    group = _constraint_group(view)
    if group is None:
        return done
    try:
        placement = sketch.getGlobalPlacement()
        size = icon_size()
    except Exception:
        return done
    for i, _second in symmetric_points(sketch):
        if i >= group.getNumChildren():
            continue
        sep = group.getChild(i)
        try:
            if sep.getNumChildren() < 3 or sep.getChild(0).getTypeId().getName().getString() != "SoDatumLabel":
                continue
            c = sketch.Constraints[i]
            p1 = sketch.getPoint(c.First, int(c.FirstPos))
            label = sep.getChild(0)
            if label.pnts.getNum() >= 2:
                a = label.pnts[0]
                label.pnts.set1Value(1, a[0], a[1], a[2])
            # the glyph's centre: half a square plus the offset right of and below the point
            t = sep.getChild(1)
            z = t.translation.getValue()[2]
            t.translation.setValue(p1.x, p1.y, z)
            # the square's top left corner at the point, a few pixels off it whatever the zoom
            from pivy import coin
            img = sep.getChild(2)
            if img.isOfType(coin.SoImage.getClassTypeId()):
                img.horAlignment.setValue(coin.SoImage.LEFT)
                img.vertAlignment.setValue(coin.SoImage.TOP)
                _pad(img, int(round(SYMMETRIC_OFFSET * _ratio(view))))
            done.append(i)
        except Exception as _fw_err:
            _fw_log("fwsketch/glyphs.py:paint_symmetric", _fw_err)
    return done


def paint_collinear(view, sketch):
    """SolidWorks' Collinear glyph on FreeCAD's line-to-line Tangent relations."""
    collinear[:] = []
    if not wanted():
        return collinear
    ids = _collinear_ids(sketch)
    if not ids:
        return collinear
    group = _constraint_group(view)
    if group is None:
        return collinear
    for i in sorted(ids):
        if not 0 <= i < group.getNumChildren():
            continue
        sep = group.getChild(i)
        try:
            n = sep.getNumChildren()
        except Exception:
            continue
        for k in ICON_INDEXES:
            mine = _ids(sep.getChild(k + 1)) if n > k + 1 else set()
            if mine and mine <= ids and n > k and _swap_square(sep.getChild(k), "SW_Collinear"):
                if i not in collinear:
                    collinear.append(i)
    return collinear


patterned = []   # constraint indexes whose glyph became SolidWorks' Patterned, the last paint()


def paint_patterned(view, sketch):
    """SolidWorks' Patterned glyph on the Equal sides of FreeWorks' polygons (polygon.py) and on the Equals of a sketch
    pattern's copies (patternties.py)."""
    patterned[:] = []
    if not wanted():
        return patterned
    try:
        from .patternties import COPY
        from .polygon import pattern_group
    except Exception:
        return patterned
    ids = {i for i, c in enumerate(sketch.Constraints)
           if c.Type == "Equal" and (pattern_group(c.Name) is not None or c.Name.startswith(COPY))}
    if not ids:
        return patterned
    group = _constraint_group(view)
    if group is None:
        return patterned
    constraints = sketch.Constraints
    for _i, node, mine in _nodes_of(group, sketch, ids):
        equals = {m for m in mine if constraints[m].Type == "Equal"}
        # at an entity with an Equal of its own too the = stays
        if equals <= ids and (_swap_square(node, "SW_Patterned") if mine == equals else
                              _swap_stacked(node, "SW_Patterned", "Constraint_EqualLength")):
            patterned.extend(sorted(equals - set(patterned)))
    return patterned


grouped = {}     # constraint index: group number shown on its glyph, the last paint()


def group_numbers(sketch):
    """{constraint index: group number (1, 2, ...)} for the relations of SolidWorks 2026 Relation
    Groups (relationspm names them FWGroup_<k>_<j>, FWGroup_C<k>_<j> for Coradial)."""
    import re
    keys, out = [], {}
    for i, c in enumerate(sketch.Constraints):
        m = re.match(r"FWGroup_(C?\d+)_\d+$", c.Name or "")
        if m:
            if m.group(1) not in keys:
                keys.append(m.group(1))
            out[i] = keys.index(m.group(1)) + 1
    return out


def _number_image(node, number):
    """Redraws the number beside the square of FreeCAD's glyph image as the group number, in the
    square's colour (SolidWorks: the members of a group show the same number)."""
    from pivy import coin
    try:
        if not node.isOfType(coin.SoImage.getClassTypeId()):
            return False
        text = node.image.get()
        parts = getattr(text, "getString", lambda: str(text))().split()
        w, h, nc = int(parts[0]), int(parts[1]), int(parts[2])
        if nc != 4 or len(parts) < 3 + w * h:
            return False
        px = [int(x, 16) for x in parts[3:3 + w * h]]
        rows = [r for r in range(h) if px[r * w] & 0xFF]
        if not rows:
            return False
        side = len(rows)
        colour = px[rows[0] * w] & 0xFFFFFF00
        font = QtGui.QFont(QtWidgets.QApplication.font())
        font.setPixelSize(max(6, int(side * 0.75)))
        font.setBold(True)
        label = "" if number is None else str(number)
        tw = int(QtGui.QFontMetrics(font).horizontalAdvance(label)) + 2 if label else 0
        W = side + tw
        img = QtGui.QImage(W, h, QtGui.QImage.Format_ARGB32)
        img.fill(QtCore.Qt.transparent)
        p = QtGui.QPainter(img)
        p.setFont(font)
        p.setPen(QtGui.QColor((colour >> 24) & 0xFF, (colour >> 16) & 0xFF, (colour >> 8) & 0xFF))
        p.drawText(QtCore.QRectF(side + 1, 0, tw, h), int(QtCore.Qt.AlignLeft | QtCore.Qt.AlignBottom), label)
        p.end()
        out = []
        for r in range(h):                    # SoImage rows run bottom up, QImage rows top down
            y = h - 1 - r
            for x in range(W):
                if x < side and x < w:
                    out.append(px[r * w + x])
                else:
                    a = QtGui.QColor.fromRgba(img.pixel(x, y)).alpha()
                    out.append((colour | a) if a else 0)
        node.image.set("%d %d %d %s" % (W, h, nc, " ".join("0x%08x" % v for v in out)))
        return True
    except Exception:
        return False


def paint_grouped(view, sketch):
    """The group number on the glyphs of the relations in a Relation Group."""
    grouped.clear()
    if not wanted():
        return grouped
    nums = group_numbers(sketch)
    if not nums:
        return grouped
    group = _constraint_group(view)
    if group is None:
        return grouped
    for i, k in sorted(nums.items()):
        if not 0 <= i < group.getNumChildren():
            continue
        sep = group.getChild(i)
        try:
            n = sep.getNumChildren()
        except Exception:
            continue
        for j in ICON_INDEXES:
            mine = _ids(sep.getChild(j + 1)) if n > j + 1 else set()
            if mine and all(nums.get(m) == k for m in mine) and n > j and _number_image(sep.getChild(j), k):
                grouped[i] = k
    return grouped


def _number_squares(node, sketch, each):
    """Writes the numbers beside the squares of FreeCAD's glyph image anew, each once. each: the relations it stands for, one
    square for each type of them. False when a square's type is not clear."""
    w, h, px = _pixels(node) or (0, 0, ())
    side, rows = _squares(px, w, h)
    if not side or w <= side:
        return False
    kinds = {}
    for i in each:
        if sketch.Constraints[i].Type in _TWO_GLYPHS:       # only these have a number
            kinds.setdefault(sketch.Constraints[i].Type, []).append(str(i + 1))
    numbered = [r for r in rows if any(px[y * w + x] & 0xFF for y in range(r, r + side) for x in range(side, w))]
    if len(numbered) != len(kinds):
        return False
    labels = []
    for r in numbered:
        mine = list(kinds)
        if len(kinds) > 1:
            mask = _mask(px, w, r, side)
            mine = [k for k in kinds if _filled("Constraint_EqualLength" if k == "Equal" else "Constraint_Parallel", side) == mask]
        if len(mine) != 1:
            return False
        labels.append((r, ", ".join(kinds[mine[0]])))
    font = QtGui.QFont(QtWidgets.QApplication.font())
    font.setPixelSize(max(6, side))                 # as FreeCAD writes them
    font.setBold(True)
    wide = max(int(QtGui.QFontMetrics(font).horizontalAdvance(t)) + 2 for _r, t in labels)
    img = QtGui.QImage(side + wide, h, QtGui.QImage.Format_ARGB32)
    img.fill(QtCore.Qt.transparent)
    p = QtGui.QPainter(img)
    p.setFont(font)
    p.setPen(QtGui.QColor("black"))
    for r, t in labels:                             # SoImage rows run bottom up, QImage rows top down
        p.drawText(QtCore.QPointF(side, h - r), t)
    p.end()
    out = []
    for y in range(h):
        colour = px[max((r for r in rows if r <= y), default=rows[0]) * w] & 0xFFFFFF00
        out += px[y * w:y * w + side]
        for x in range(side, side + wide):
            a = QtGui.QColor.fromRgba(img.pixel(x, h - 1 - y)).alpha()
            out.append((colour | a) if a else 0)
    node.image.set("%d %d 4 %s" % (side + wide, h, " ".join("0x%08x" % v for v in out)))
    return True


def paint_doubled(view, sketch):
    """Where the two symbols of a Parallel or Equal lie on each other, zoomed out, FreeCAD draws one with the relation's
    number twice ("18, 18"): each number once. After paint_named(); how many glyphs were redrawn."""
    group = _constraint_group(view) if wanted() else None
    if group is None:
        return 0
    done, several, single = 0, [], []
    for i, c in enumerate(sketch.Constraints[:group.getNumChildren()]):
        if c.Type not in _TWO_GLYPHS or c.InVirtualSpace or i in grouped:
            continue
        sep = group.getChild(i)
        for k in ICON_INDEXES:
            if sep.getNumChildren() <= k + 1 or _blank(sep.getChild(k)):
                continue
            node, info = sep.getChild(k), sep.getChild(k + 1)
            text = _text(info)
            each = [x.strip() for x in _whole.get(text, text).split(",")]
            if len(set(each)) == len(each) or not all(x.isdigit() for x in each) or any(info == row[-1] for row in stacks + marked):
                continue
            if text not in _whole:
                if not _number_squares(node, sketch, [int(x) for x in dict.fromkeys(each)]):
                    continue
                _one_click(info)            # the places of the old numbers took clicks too
                done += 1
            w, h, px = _pixels(node)
            if len(_squares(px, w, h)[1]) > 1:
                several.append((sep, node, info))
            else:
                single.append((node, info))
    _keep(stacks, stacks + several)
    _keep(marked, marked + single)
    return done


named = []       # constraint indexes whose name was taken off their glyph, the last paint()


def paint_named(view, sketch):
    """FreeCAD writes a named relation's name beside its glyph ("Patterned0_3", "FWOffset_2"...).
    SolidWorks shows the glyph alone: the name goes (Relation Group members show their number)."""
    named[:] = []
    _keep(stacks, [])
    _keep(marked, [])
    if not wanted():
        return named
    ids = {i for i, c in enumerate(sketch.Constraints) if c.Name and i not in grouped}
    if not ids:
        return named
    group = _constraint_group(view)
    if group is None:
        return named
    several, single = [], []
    for i, node, mine in _nodes_of(group, sketch, ids):
        if mine & set(grouped):
            continue
        sep = group.getChild(i)
        info = next(sep.getChild(k + 1) for k in ICON_INDEXES if sep.getNumChildren() > k + 1 and sep.getChild(k) == node)
        squares = _drop_names(node, info)
        if squares:
            named.extend(sorted((mine & ids) - set(named)))
        if squares > 1:
            several.append((sep, node, info))
        elif squares:
            single.append((node, info))
    _keep(stacks, several)
    _keep(marked, single)
    return named


_SELECTION_ONLY = [False]       # set while SelectionRepaint repaints


def _place_parallel_stack(sep, directions):
    """An H/V icon may be inside a Parallel image, leaving its own image empty.
    The second translation is relative to the first. Keep the other line's
    glyph at its previous screen offset when changing the side of a stack.
    """
    if sep.getNumChildren() <= ICON_INDEXES[1] + 1:
        return 0
    old_x = old_y = new_x = new_y = 0.0
    moved = 0
    for k in ICON_INDEXES:
        ids = _ids(sep.getChild(k + 1))
        if not ids:
            continue
        node = sep.getChild(k - 1)
        x, y, z = node.translation.getValue().getValue()
        old_x, old_y = old_x + x, old_y + y
        dest_x, dest_y = old_x, old_y
        if len(ids) > 1:
            axes = {directions[i] for i in ids if i in directions}
            off = max(abs(old_x), abs(old_y))
            if axes == {"Horizontal"}:
                dest_x, dest_y = 0.0, -off
            elif axes == {"Vertical"}:
                dest_x, dest_y = off, 0.0
        dx, dy = dest_x - new_x, dest_y - new_y
        if abs(x - dx) > 1e-7 or abs(y - dy) > 1e-7:
            node.translation.setValue(dx, dy, z)
            moved += 1
        new_x, new_y = dest_x, dest_y
    return moved


def place_hv(view, sketch):
    """SolidWorks puts a Horizontal glyph below its line and a Vertical glyph on its right,
    whichever way the line was drawn (PC recheck 11-11); FreeCAD puts them on the line's left as
    drawn. The offset FreeCAD gave is kept, only its side changes. Returns how many moved."""
    if not wanted() or _SELECTION_ONLY[0]:
        # a preselection or selection repaint: FreeCAD recolours the glyphs then but does not
        # move them, and a pass over every H/V glyph cost 80 ms a hover in a 640 H/V sketch
        # (review 1119 perf4)
        return 0
    group = _constraint_group(view)
    if group is None:
        return 0
    moved = 0
    constraints = sketch.Constraints
    directions, parallels, axes = {}, [], set()
    for i, c in enumerate(constraints):
        if c.Type == "Parallel":
            parallels.append(i)
            continue
        if c.Type not in ("Horizontal", "Vertical") or c.First < 0 or int(c.FirstPos) != 0 \
                or c.Second not in (-2000, None) or i >= group.getNumChildren():
            continue
        axes.add(c.First)
        directions[i] = c.Type
        sep = group.getChild(i)
        if sep.getNumChildren() < ICON_INDEXES[0]:
            continue        # a dimension's: the scene still shows a change that was taken back (getChild past the end crashes)
        try:
            node = sep.getChild(ICON_INDEXES[0] - 1)
            if not hasattr(node, "translation"):
                continue
            t = node.translation.getValue().getValue()
        except Exception:
            continue
        off = max(abs(t[0]), abs(t[1]))
        want = (0.0, -off, t[2]) if c.Type == "Horizontal" else (off, 0.0, t[2])
        if off > 0.0 and (abs(t[0] - want[0]) > 1e-9 or abs(t[1] - want[1]) > 1e-9):
            node.translation.setValue(*want)
            moved += 1
    if directions:
        for i in parallels:
            if constraints[i].First not in axes and constraints[i].Second not in axes:
                continue
            if i < group.getNumChildren():
                try:
                    moved += _place_parallel_stack(group.getChild(i), directions)
                except Exception as err:
                    _fw_log("fwsketch/glyphs.py:parallel stack", err)
    return moved


def _packed_rgb(name, fallback):
    try:
        v = App.ParamGet("User parameter:BaseApp/Preferences/View").GetUnsigned(name, fallback)
    except Exception:
        v = fallback
    return ((v >> 24) & 255) / 255.0, ((v >> 16) & 255) / 255.0, ((v >> 8) & 255) / 255.0


def merged_points(view):
    """FreeCAD draws every point in a Coincident relation of an under defined sketch in the
    relation-glyph colour (View/ConstrainedIcoColor, our SolidWorks glyph green). SolidWorks draws
    merged endpoints in the sketch line colour with no glyph (view/display audit 11-19, shots 07
    and 09). Those points get the under defined line colour back; fully defined, selected and
    preselected points keep FreeCAD's colour. Returns how many changed."""
    from pivy import coin
    green = _packed_rgb("ConstrainedIcoColor", 0x00CC33FF)
    line = _packed_rgb("EditedEdgeColor", 0x0000FFFF)
    changed = 0
    for layer in range(16):
        sa = coin.SoSearchAction()
        sa.setName("PointsMaterials_%d" % layer)
        sa.setInterest(coin.SoSearchAction.ALL)
        sa.apply(view.getSceneGraph())
        paths = sa.getPaths()
        if paths.getLength() == 0:
            break
        for k in range(paths.getLength()):
            m = paths[k].getTail()
            if not hasattr(m, "diffuseColor"):
                continue
            field = m.diffuseColor
            hits = []
            r, g, b = green
            for i, color in enumerate(field.getValues()):
                x, y, z = color.getValue()
                if abs(x - r) < 0.003 and abs(y - g) < 0.003 and abs(z - b) < 0.003:
                    hits.append(i)
            if not hits:
                continue
            field.enableNotify(False)
            try:
                for i in hits:
                    field.set1Value(i, coin.SbColor(*line))
            finally:
                field.enableNotify(True)
            field.touch()
            changed += len(hits)
    return changed


def paint(view, sketch, yellow, red):
    """As _paint(), FreeCAD's nodes looked up once."""
    from .. import teardown
    if not teardown.alive(sketch) or not teardown.alive(view):
        painted.clear()
        return painted          # the sketch's document closed before this repaint ran
    with glyphrows.once(view):
        return _paint(view, sketch, yellow, red)


def _paint(view, sketch, yellow, red):
    """Puts the clash colours on the dimensions and glyphs of the clashing relations (0-based
    constraint indexes). FreeCAD's own colours come back by themselves on its next redraw."""
    from . import scene
    painted.clear()
    try:
        paint_collinear(view, sketch)
    except Exception as _fw_err:
        _fw_log("fwsketch/glyphs.py:516", _fw_err)
    try:
        place_hv(view, sketch)
    except Exception as _fw_err:
        _fw_log("fwsketch/glyphs.py:520", _fw_err)
    try:
        paint_patterned(view, sketch)
    except Exception as _fw_err:
        _fw_log("fwsketch/glyphs.py:524", _fw_err)
    try:
        paint_grouped(view, sketch)
    except Exception as _fw_err:
        _fw_log("fwsketch/glyphs.py:528", _fw_err)
    try:
        paint_named(view, sketch)
    except Exception as _fw_err:
        _fw_log("fwsketch/glyphs.py:532", _fw_err)
    try:
        paint_doubled(view, sketch)
    except Exception as _fw_err:
        _fw_log("fwsketch/glyphs.py:doubled", _fw_err)
    try:
        merged_points(view)
    except Exception as _fw_err:
        _fw_log("fwsketch/glyphs.py:merged_points", _fw_err)
    try:            # Coincident / Concentric squares (FreeCAD draws none): a Qt overlay, no Coin node
        from . import pointglyphs
        pointglyphs.update(view, sketch)
    except Exception as _fw_err:
        _fw_log("fwsketch/glyphs.py:pointglyphs", _fw_err)
    try:
        fill_marks(view)
    except Exception as _fw_err:
        _fw_log("fwsketch/glyphs.py:fill_marks", _fw_err)
    try:
        paint_symmetric(view, sketch)
    except Exception as _fw_err:
        _fw_log("fwsketch/glyphs.py:symmetric", _fw_err)
    try:            # dimdisp-1127: Display As Linear / Foreshorten reshape FreeCAD's radius and diameter labels
        from .. import dimdisplay
        dimdisplay.paint(view, sketch)
    except Exception as _fw_err:
        _fw_log("fwsketch/glyphs.py:dimdisplay", _fw_err)
    if not yellow and not red:
        return painted
    trace.note("glyphs paint %s %s" % (list(yellow), list(red)))
    group = _constraint_group(view)
    if group is None:
        return painted
    constraints = sketch.Constraints
    clash = set(yellow) | set(red)
    # scene's colour settings, or its SolidWorks constants before that change is in
    conflict = getattr(scene, "conflict_color", lambda: scene.CONFLICT_COLOR)()
    unsolvable = getattr(scene, "unsolvable_color", lambda: scene.UNSOLVABLE_COLOR)()
    for indexes, colour in ((yellow, conflict), (red, unsolvable)):
        for i in indexes:
            if not 0 <= i < group.getNumChildren() or i >= len(constraints):
                continue
            sep = group.getChild(i)
            try:
                n = sep.getNumChildren()
            except Exception:
                continue
            if n > LABEL_INDEX and _set_label(sep.getChild(LABEL_INDEX), colour):
                painted[i] = "label"
                continue
            for k in ICON_INDEXES:
                # fix263: FreeCAD stacks the glyphs of one entity into one image (a clashing
                # Vertical on a Horizontal line: one square standing for both); it takes the clash
                # colour as soon as one of its relations clashes, else the clash could not be seen
                # (look audit AQ1: the clashing V glyph stayed green)
                ids = _ids(sep.getChild(k + 1)) if n > k + 1 else set()
                if ids and ids & clash and _set_icon(sep.getChild(k), colour):
                    painted[i] = "icon"
    return painted


class SelectionRepaint:
    """FreeCAD repaints the constraint colours on every preselection and selection change: the
    clash colours go back on a moment later.

    It draws the names beside the glyphs again too, as part of the picture, and the picture takes the click: a pointer that
    moved on before the names were off found the relation up to a name's length from its glyph (a polygon's side could not be
    picked in its middle). So the names go before the pointer's next event gets to FreeCAD (names: the call that takes them
    off), less often in a sketch so big that it takes long."""

    EVENTS = (QtCore.QEvent.MouseMove, QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseButtonDblClick)
    SLOW = 0.04         # seconds

    def __init__(self, again, names=None, view=None):
        self.again = again
        self.names = names
        self.view = view
        self._pending = False
        self._named = False         # names may be back on the glyphs
        self._rest = 0.0            # not before this time again
        self.cost = 0.0             # of the last time, for tests
        Gui.Selection.addObserver(self)
        if names is not None:
            from .. import events
            events.register(self._key(), self.EVENTS, self._before)

    def _key(self):
        return "glyph-names-%d" % id(self)

    def stop(self):
        try:
            Gui.Selection.removeObserver(self)
        except Exception as _fw_err:
            _fw_log("fwsketch/glyphs.py:577", _fw_err)
        if self.names is not None:
            from .. import events
            events.unregister(self._key())
        _keep(stacks, [])
        _keep(marked, [])

    def _before(self, _obj, event):
        if (self._named or drawn_again()) and time.perf_counter() >= self._rest:
            self._named = False
            t = time.perf_counter()
            self.names()
            now = time.perf_counter()
            self.cost = now - t
            if self.cost > self.SLOW:
                self._rest = now + 10 * self.cost
        if stacks and self.view is not None:
            port = self.view.graphicsView().viewport()
            aim(self.view, port.mapFromGlobal(event.globalPosition()))
        return False

    def _later(self, *_args):
        self._named = True
        if self._pending:
            return
        self._pending = True
        QtCore.QTimer.singleShot(0, self._run)

    def _run(self):
        self._pending = self._named = False
        _SELECTION_ONLY[0] = True
        try:
            self.again()
        except Exception as _fw_err:
            _fw_log("fwsketch/glyphs.py:590", _fw_err)
        finally:
            _SELECTION_ONLY[0] = False

    setPreselection = removePreselection = addSelection = removeSelection = clearSelection = _later
    setSelection = _later
