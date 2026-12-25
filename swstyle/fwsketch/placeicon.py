# SPDX-License-Identifier: LGPL-2.1-or-later
"""The relation icons of a sketch edited in place, on a part inside an assembly: the pointer finds them there.

FreeCAD looks for an icon by its place on the screen, and asks the window of the sketch's own document for that place. In an
assembly the sketch is open in another window: its lines are found (placepick.py), its icons never. So while such a sketch
is open, the icon under the pointer is looked for here, in the window it is drawn in. It is lit and picked under the name
FreeCAD gives everything else in that sketch, and whoever asks for picks gets the relation as in the part's own window.

A sketch point goes before an icon, an icon before a line, as in FreeCAD. Nothing is here while no such sketch is open."""
import re

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtGui

from .. import events, viewpixel
from ..safeguards import valid
from . import glyphs, toolbase

_E = QtCore.QEvent
_TYPES = (_E.MouseMove, _E.MouseButtonPress, _E.MouseButtonDblClick, _E.MouseButtonRelease, _E.Leave)
NAME = "place-icon"
EDGE_PX = 3             # it takes an icon this far beside it too
ROUGH_PX = 80           # farther than this from an icon's middle the pointer is not on it, however many are stacked
POINT_PX = 10           # FreeCAD finds a sketch point this far from it
_FAR = QtCore.QPointF(-10000, -10000)


def _rows(sketch, info, squares):
    """The relations of each square of an icon, top one first: FreeCAD stacks one square for each type."""
    text = glyphs._text(info)
    ids = [int(x) for x in re.findall(r"\d+", glyphs._whole.get(text, text))]
    constraints, out = sketch.Constraints, []
    for i in dict.fromkeys(i for i in ids if i < len(constraints)):
        kind = constraints[i].Type
        if out and out[-1][0] == kind:
            out[-1][1].append(i)
        else:
            out.append((kind, [i]))
    return [found for _kind, found in out] if len(out) == squares else [[i for _k, found in out for i in found]] * squares


def _field(node, name):
    return node.getField(name).getValue().getValue()


class _Icons:
    """The icons of one open sketch in one view."""

    def __init__(self, view, sketch, top, path):
        self.view, self.sketch, self.top, self.path = view, sketch, top, path
        self.quarter = view.graphicsView()
        self.lit = []               # constraint indexes of the icon under the pointer
        self.images = None, []      # _images() of the group, while it is the same
        self.pictures = {}          # _picture() of each image, while it is the same
        self.held = False           # the left button went down on it

    # -- looking
    def _pixel(self, pos):
        """pos (as Qt counts) in the view's own pixels, from below."""
        ratio = self.quarter.viewport().devicePixelRatioF()
        return pos.x() * ratio, self._region().getWindowSize()[1] - 1 - pos.y() * ratio

    def _region(self):
        return self.view.getViewer().getSoRenderManager().getViewportRegion()

    def under(self, pos):
        """The constraint indexes of the icon at pos, [] for none."""
        from pivy import coin
        group = glyphs._constraint_group(self.view)
        if group is None or not group.getNumChildren():
            return []
        x, y = self._pixel(pos)
        m = self.gdoc().EditingTransform
        a = m.A
        root = coin.SoSeparator()
        root.ref()
        try:
            place = coin.SoMatrixTransform()
            place.matrix.setValue(*(a[4 * k + i] for i in range(4) for k in range(4)))
            for node in (self.view.getCameraNode(), place, group):
                root.addChild(node)
            zoom = None
            for node, info, rough, off in self._images(group):
                if zoom is None and off.Length > 1e-9:      # the same for all, but for a little in perspective
                    zoom = (m.inverse().multVec(self._at(root, node)) - rough).Length / off.Length
                px, py = viewpixel.on_screen(self.view, m.multVec(rough + off * (zoom or 0.0)))
                if abs(px - x) > ROUGH_PX or abs(py - y) > ROUGH_PX:
                    continue
                w, h = self._picture(node)[:2]
                if abs(px - x) > w / 2.0 + 3 * EDGE_PX or abs(py - y) > h / 2.0 + 3 * EDGE_PX:
                    continue
                found = self._square(node, info, x, y, *viewpixel.on_screen(self.view, self._at(root, node)))
                if found:
                    return [] if self._point_near(m, x, y) else found
        finally:
            root.unref()
        return []

    def _images(self, group):
        """[(image, its text, the place it belongs to, how far from it in the icon's own measure)]"""
        from pivy import coin
        key = group.getNodeId()             # another one as soon as anything in it changes
        if self.images[0] == key:
            return self.images[1]
        kind, found = coin.SoImage.getClassTypeId(), []
        for i in range(group.getNumChildren()):
            sep = group.getChild(i)
            place, off, count = App.Vector(), App.Vector(), sep.getNumChildren()
            for k in glyphs.ICON_INDEXES:
                if count <= k + 1:
                    break
                node = sep.getChild(k)
                if not node.isOfType(kind):
                    break
                move = sep.getChild(k - 1)
                place = place + App.Vector(*_field(move, "abPos"))
                off = off + App.Vector(*_field(move, "translation"))
                if not glyphs._blank(node):
                    found.append((node, sep.getChild(k + 1), place, off))
        self.images = key, found
        return found

    def _at(self, root, node):
        """The middle of an icon in the model."""
        from pivy import coin
        look = coin.SoSearchAction()
        look.setNode(node)
        look.apply(root)
        walk = coin.SoGetMatrixAction(self._region())
        walk.apply(look.getPath())
        return App.Vector(*walk.getMatrix().multVecMatrix(coin.SbVec3f(0, 0, 0)).getValue())

    def _picture(self, node):
        """(width, height, side of a square, first row of each, rows with a name or number beside them) of an icon."""
        key = node.getNodeId()              # another one as soon as the picture changes
        if key not in self.pictures:
            if len(self.pictures) > 4000:
                self.pictures.clear()
            w, h, px = glyphs._pixels(node) or (0, 0, ())
            side, starts = glyphs._squares(px, w, h)
            named = [r for r in starts if any(v & 0xFF for k in range(r, r + side) for v in px[k * w + side:(k + 1) * w])]
            self.pictures[key] = w, h, side, starts, named
        return self.pictures[key]

    def _square(self, node, info, x, y, cx, cy):
        """The relations of the square at x, y in the icon whose middle is at cx, cy."""
        w, h, side, starts, named = self._picture(node)
        # from the left and from above, to the pixel as FreeCAD counts; the names beside the squares belong to them
        left, down = x - cx + w / 2.0, cy - y + h / 2.0
        if not side or not (-EDGE_PX - 1 < left < w + EDGE_PX and -EDGE_PX - 1 < down < h + EDGE_PX):
            return []
        rows = _rows(self.sketch, info, len(starts))
        order = sorted(starts, reverse=True)                 # the image runs bottom up, the relations top down
        reach = [r for r in (starts if left < side + EDGE_PX else named)
                 if abs(y - (cy - h / 2.0 + r + side / 2.0)) < side / 2.0 + EDGE_PX + 1]
        if not reach:
            return []
        near = min(reach, key=lambda r: abs(y - (cy - h / 2.0 + r + side / 2.0)))
        return rows[order.index(near)]

    def _point_near(self, m, x, y):
        s = self.sketch
        spots = [App.Vector()]
        for i, geo in enumerate(s.Geometry):
            kind = type(geo).__name__
            for pos in ((1, 2) if kind == "LineSegment" else (1,) if kind == "Point" else (3,) if kind == "Circle" else (1, 2, 3)):
                try:
                    spots.append(s.getPoint(i, pos))
                except Exception:       # a curve without such a point
                    continue
        for p in spots:
            px, py = viewpixel.on_screen(self.view, m.multVec(p))
            if (px - x) ** 2 + (py - y) ** 2 <= POINT_PX ** 2:
                return True
        return False

    # -- telling
    def gdoc(self):
        return Gui.getDocument(self.top)

    def _names(self, ids):
        return ["%sConstraint%d" % (self.path[1], i + 1) for i in ids]

    def light(self, ids, event):
        if ids == self.lit:
            return
        if ids:
            if not self.lit:            # the line FreeCAD has lit goes out
                self._hover(QtGui.QMouseEvent(_E.MouseMove, _FAR, _FAR, QtCore.Qt.NoButton, QtCore.Qt.NoButton, event.modifiers()))
            Gui.Selection.setPreselection(self.path[0], self._names(ids)[0])
        elif self.lit:
            Gui.Selection.clearPreselection()
        self.lit = ids

    def _hover(self, event):
        events.pass_on(self.quarter, event)
        QtCore.QCoreApplication.sendEvent(self.quarter, QtCore.QEvent(_E.User))      # now, not with the next move

    def pick(self):
        """As FreeCAD's click on an icon: in, or out when it was picked."""
        doc, top = self.path[0].Document.Name, self.path[0].Name
        mine = {glyph for entry in Gui.Selection.getSelectionEx(self.sketch.Document.Name) if entry.Object == self.sketch
                for glyph in (s.split(".")[-1] for s in entry.SubElementNames)}
        for name in self._names(self.lit):
            if name.split(".")[-1] in mine:
                Gui.Selection.removeSelection(doc, top, name)
            else:
                Gui.Selection.addSelection(doc, top, name)

    # -- the pointer
    def handle(self, obj, event):
        # everybody who watches the viewport has had the event when it comes to the view itself (as in tallpick.py)
        if obj is not self.quarter:
            return False
        kind = event.type()
        if kind == _E.Leave:
            self.light([], event)
            return False
        if kind == _E.MouseMove:
            if self.held:
                return True
            if event.buttons() != QtCore.Qt.NoButton or self._tool():
                self.lit = []
                return False
            self.light(self.under(event.position()), event)
            return bool(self.lit)
        if event.button() != QtCore.Qt.LeftButton:
            return False
        if kind == _E.MouseButtonRelease:
            held, self.held = self.held, False
            if held:
                self.pick()
            return held
        if self._tool():
            return False
        self.light(self.under(event.position()), event)
        self.held = bool(self.lit)
        return self.held

    def _tool(self):
        """A sketch tool has the pointer: it takes no icons."""
        return toolbase.active() is not None or self.quarter.viewport().cursor().shape() == QtCore.Qt.BitmapCursor


_now = []


def _handle(obj, event):
    for icons in tuple(_now):
        if valid(icons.quarter) and icons.handle(obj, event):
            return True
    return False


def _path(gdoc, sketch):
    """(object, name in front of the element): how FreeCAD names what is in this sketch."""
    from .. import asmincontext
    ctx = asmincontext._context()
    if ctx is not None and ctx[0].Document == gdoc.Document:
        for sub in ("%s.%s." % (ctx[1].Name, sketch.Name), "%s.%s.%s." % (ctx[1].Name, ctx[2].Name, sketch.Name)):
            if ctx[0].getSubObject(sub, 1) == sketch:
                return ctx[0], sub
    return sketch, ""


def refresh(edited):
    """edited: (FreeCAD's window document, the sketch) for each sketch open in another document's window."""
    _now[:] = [_Icons(view, sketch, gdoc.Document.Name, _path(gdoc, sketch))
               for gdoc, sketch in edited for view in gdoc.mdiViewsOfType("Gui::View3DInventor")]
    if _now:
        events.register(NAME, _TYPES, _handle)
    else:
        events.unregister(NAME)
