# SPDX-License-Identifier: LGPL-2.1-or-later
"""The Sweep and Loft pages name their picks in the graphics area: "Profile(Sketch1)", "Path(Sketch2)", "Guide Curve(Sketch3)".

SOLIDWORKS puts such a label beside each profile, path, guide curve and centerline while the page is open, so that the
order of a loft's profiles can be read off the model. The name in brackets is the one in the page's box; a whole sketch
has one label, and so has a chain of edges (Open Group<1>).

pagepicks.py, which colours the picks, calls show() each time it looks at the boxes of the page and drop() when the page
closes. A label has a strip in the colour of its box, a grey one while the box's group is closed. It lets every click
through, is in no file, moves with the view and makes room for the labels before it (filletpm.Callout).
Mod/FreeWorks PagePickLabels, on by default."""

from types import SimpleNamespace

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtWidgets

from . import filletpm

SETTING = "PagePickLabels"
NAME = "SWPickLabel"
MOST = 24           # labels at most: more only hide the model
FOLDED = "#7a7a7a"  # the strip of a pick whose group is closed: its box has no colour then
ROLES = {"Profile": "Profile", "Profiles": "Profile", "Path": "Path", "Guides": "Guide Curve", "Centerline": "Centerline"}
SOLID = ("Sweep", "Cut-Sweep", "Loft", "Cut-Loft")
SURFACE = ("SurfaceSweep", "SurfaceLoft")


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(SETTING, True)
    except Exception:
        return False


def named(feature):
    """True for the sweeps and lofts, solid, cut and surface."""
    return getattr(feature, "SWStyleKind", "") in SOLID or type(getattr(feature, "Proxy", None)).__name__ in SURFACE


def _role(box):
    name = box.objectName()
    return next((ROLES.get(name[len(start):]) for start in ("SWStyle_", "SWSurf") if name.startswith(start)), None)


def _rows(texts, picks):
    """[(name, its picks)]: the rows of a box with what each stands for. picks: [(object, element name or "")]."""
    from . import simplefeature
    if len(texts) == len(picks):
        rows = [(text, [pick]) for text, pick in zip(texts, picks)]
    else:
        chains = simplefeature.group_rows([pick if pick[1] else pick[0] for pick in picks])
        if [text for text, _index in chains] == texts:
            rows = [(text, [picks[i] for i in index]) for text, index in chains]
        elif len(texts) == 1:
            rows = [(texts[0], picks)]
        else:
            return []
    out = {}
    for text, held in rows:
        source = held[0][0]
        if source.isDerivedFrom("Part::Part2DObject") and len(held) == 1:
            text, held = source.Label, [(source, "")]          # whichever of its lines was clicked, the sketch is taken
        out.setdefault((text, source.Name), held)
    return [(text, held) for (text, _name), held in out.items()]


def _point(role, held):
    """Where the label points to, in the coordinates of the first pick's body: a profile's first corner, the middle of a curve."""
    edges = []
    for obj, sub in held:
        shape = obj.Shape.getElement(sub.rsplit(".", 1)[-1]) if sub else obj.Shape
        if shape.ShapeType == "Vertex":
            return shape.Point
        edges += shape.OuterWire.Edges if shape.ShapeType == "Face" else shape.Edges
        if not edges and shape.Vertexes:
            return shape.Vertexes[0].Point
    if role == "Profile":
        return edges[0].firstVertex(True).Point if edges[0].Vertexes else edges[0].valueAt(edges[0].FirstParameter)
    half, best = sum(e.Length for e in edges) / 2.0, edges[0]
    for best in edges:
        if half <= best.Length:
            break
        half -= best.Length
    return best.valueAt(best.getParameterByLength(min(half, best.Length)))


def _in_use(box):
    """True for a box that shows, or would if its group were open. A box the page's options took away is hidden itself,
    or its group is; in a closed group it is the group's content that is hidden."""
    if box.isVisible():
        return True
    part = box
    while part is not None and not part.isHidden():
        part = part.parentWidget()
    return part is not None and part is not box and part.parentWidget() is not None and part.parentWidget().inherits("QSint::ActionGroup")


def _all_boxes(boxes):
    """The page's boxes [(box, strip)] and those of its closed groups [(box, 0)]."""
    from . import propertymanager
    seen = {box for box, _strip in boxes}
    page = boxes[0][0].parentWidget()
    while page is not None and not page.inherits("Gui::TaskView::TaskView") and page.parentWidget() is not None:
        page = page.parentWidget()
    more = [box for box in page.findChildren(QtWidgets.QWidget)
            if _role(box) and box not in seen and propertymanager._selection_box(box) and _in_use(box)] if page is not None else []
    return list(boxes) + [(box, 0) for box in more]


class Label(filletpm.Callout):
    """One name with its line to the model. The callout places it; there is nothing to type and nothing to click."""

    def __init__(self, view_widget, prior, source, text, point, colour):
        super().__init__(SimpleNamespace(obj=source, doc=source.Document), view_widget, prior)
        self.setObjectName(NAME)
        self.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents)
        self.setStyleSheet("QFrame#%s { background: white; border: 1px solid #7a7a7a; border-left: 5px solid %s; }"
                           "QLabel { color: black; padding: 0 3px; }" % (NAME, colour))
        self.words = QtWidgets.QLabel(text, self)
        self.words.setTextFormat(QtCore.Qt.PlainText)
        self.grid.addWidget(self.words, 0, 0)
        self.adjustSize()
        self.anchor = point
        self.mdi = Gui.getMainWindow().findChild(QtWidgets.QMdiArea)
        self.place()

    def place(self):
        """Only in the view in front: not over another document's, nor over a second view of this one."""
        window = self.mdi.currentSubWindow() if filletpm.alive(self) and self.mdi is not None else None
        if window is None or not window.isAncestorOf(self):
            self.hide()
            return
        super().place()


def wanted(boxes, picks_of, colour_of):
    """[(source, text, point, colour)] of the page's boxes [(box, strip)]."""
    from . import pagepicks
    out = []
    for box, strip in _all_boxes(boxes):
        role = _role(box)
        if role is None:
            continue
        colour = "#%02x%02x%02x" % tuple(int(round(c * 255)) for c in colour_of(strip)) if strip else FOLDED
        for text, held in _rows([t for t in pagepicks._rows(box) if t.strip()], picks_of(box)):
            out.append((held[0][0], "%s(%s)" % (role, text), _point(role, held), colour))
    return out[:MOST]


def _same(old, items, view):
    return len(old) == len(items) and all(
        filletpm.alive(label) and label.parentWidget() is view and label.item[0] is source and label.item[1] == text
        and (label.item[2] - point).Length < 1e-9 and label.item[3] == colour
        for label, (source, text, point, colour) in zip(old, items))


def show(old, items):
    """The labels for items (wanted) in the view in front, instead of the old ones."""
    view = filletpm._view_widget() if items else None
    if old and _same(old, items, view):
        return old
    drop(old)
    new = []
    for item in items if view is not None else ():
        new.append(Label(view, new, *item))
        new[-1].item = item
    return new


def drop(labels):
    """Takes the labels away; the empty list that is left."""
    for label in labels:
        if filletpm.alive(label):
            label.timer.stop()
            label.hide()
            label.deleteLater()
    return []
