# SPDX-License-Identifier: LGPL-2.1-or-later
"""SOLIDWORKS' Positions tab for the Advanced Hole.

The hole stands where the near side face was clicked: a first place, the first position set takes over from it. The
Positions tab opens a sketch on that face with the hole centers, to place, drag, dimension and relate them as those of a
Hole Wizard hole (holesession.py). OK on the Type tab puts the places clicked on the face into such a sketch too, so they
can be moved later. The sketch stands under the hole in the tree.

A hole without any place, from an older version or from a macro, stays in the middle of its face.
Switch: Mod/FreeWorks AdvancedHolePositions (default on).
"""
import FreeCAD as App
import Part

from . import paths
from .i18n import tr

PARAM = "AdvancedHolePositions"
NO_FACE = "Select the near side face first."
IN_PART = "Click on the face for each hole."
_clicked = []       # the point of the face selected before the command, until its page opens


def enabled():
    return paths.params().GetBool(PARAM, True)


def _log(site, err):
    App.Console.PrintLog("FreeCAD advpositions %s: %s\n" % (site, err))


def real(point):
    """A clicked point. Selected without a click, FreeCAD gives (0, 0, 0)."""
    return App.Vector(*point) if point is not None and App.Vector(*point).Length > 0 else None


def note_selection():
    """The command starts with this selection: where the face was clicked."""
    from . import contextpick
    del _clicked[:]
    for entry in contextpick.picks():
        for sub, point in zip(entry.SubElementNames, entry.PickedPoints):
            if sub.split(".")[-1].startswith("Face") and real(point) is not None:
                _clicked[:] = [App.Vector(point)]


def first_click(obj):
    """The point noted for this new hole, in its body's coordinates, when it is on its near side face."""
    from . import advancedhole
    points, _clicked[:] = list(_clicked), []
    if not points or not enabled():
        return None
    try:
        face, _out = advancedhole._near_face(obj)
    except RuntimeError:                # a round face was picked first: the page opens and says that it needs a flat one
        return None
    point = advancedhole._body_frame(obj).multVec(points[0])
    # the face on the screen is made of triangles: a click is a little off a round edge
    return point if face is not None and face.distToShape(Part.Vertex(point))[0] < 1e-2 else None


def on_face(obj, point):
    """Where a click on the page meets the near side face, in the body's coordinates: along the view, as in a sketch. The
    click itself can land in the hole that is shown there already, or on something in front of the face."""
    import FreeCADGui as Gui
    from . import advancedhole
    frame = advancedhole._body_frame(obj)
    at = frame.multVec(App.Vector(point))
    face, out = advancedhole._near_face(obj)
    view = getattr(Gui.ActiveDocument, "ActiveView", None)
    if face is None or not hasattr(view, "getViewDirection"):
        return at
    look = App.Vector(*view.getViewDirection())
    if view.getCameraType() == "Perspective":
        look = App.Vector(point) - App.Vector(*view.getCameraNode().position.getValue().getValue())
    look = frame.Rotation.multVec(look.normalize())
    height, slope = (face.Surface.Position - at).dot(out), look.dot(out)
    if abs(height) < 1e-6 or abs(slope) < 0.05:         # on it, or seen from its side
        return at
    return at + look * (height / slope)


def make_sketch(obj):
    """The sketch with the hole centers, on the near side face. Called in the page's own step."""
    from . import advancedhole
    face, _out = advancedhole._near_face(obj)
    points = advancedhole._points(obj, face)
    support, subs = obj.Face[0]
    sketch = obj.Document.addObject("Sketcher::SketchObject", "Sketch")
    obj.getParentGeoFeatureGroup().insertObject(sketch, obj, False)
    sketch.AttachmentSupport = [(support, subs if isinstance(subs, str) else subs[0])]
    sketch.MapMode = "FlatFace"
    sketch.recompute()
    obj.Positions = sketch
    for point in points:
        add_point(obj, point)
    if "PositionPoints" in obj.PropertiesList:
        obj.PositionPoints = []
    sketch.ViewObject.Visibility = False
    return sketch


def add_point(obj, point):
    """One more hole center in the hole's sketch. point: in its body's coordinates."""
    sketch = obj.Positions
    at = sketch.Placement.inverse().multVec(point)
    sketch.addGeometry(Part.Point(App.Vector(at.x, at.y, 0)))


# --------------------------------------------------------------------------- the page
def install(page):
    """The Type and Positions tabs, first on the page. Returns the bar, or None."""
    from PySide import QtCore, QtWidgets
    from . import holespec
    if not enabled():
        return None
    box = QtWidgets.QWidget()
    box.setObjectName("SWAdvancedHole_TabsBox")
    layout = QtWidgets.QVBoxLayout(box)
    layout.setContentsMargins(4, 4, 4, 0)
    bar = QtWidgets.QTabBar(box)
    bar.setObjectName("SWAdvancedHole_Tabs")
    bar.addTab(holespec.type_icon(), tr("Type"))
    bar.addTab(holespec.positions_icon(), tr("Positions"))
    bar.setExpanding(False)
    layout.addWidget(bar, 0, QtCore.Qt.AlignLeft)
    first = page.form[0]
    for name in ("swstyle_pm_title", "swstyle_pm_icon"):
        box.setProperty(name, first.property(name))
    page.form.insert(0, box)
    bar.currentChanged.connect(lambda index: index == 1 and to_positions(page, bar))
    holespec._no_header(box)
    return bar


def _stay(page, bar, text):
    bar.blockSignals(True)
    bar.setCurrentIndex(0)
    bar.blockSignals(False)
    page.error.setText(tr(text))
    page.error.setVisible(True)


def to_positions(page, bar):
    """The Positions tab: this page closes, and the sketch opens with the Hole Position page."""
    from PySide import QtCore
    from . import advancedhole, contextpick, holesession, simplefeature
    obj, doc = page.obj, page.obj.Document
    if not page._take_dimensions():
        return _stay(page, bar, page.error.text())
    if not obj.Face:
        page._activate("Face")
        return _stay(page, bar, NO_FACE)
    if contextpick.part() is not None:      # in an assembly FreeCAD edits the assembly: no sketch opens in a part
        page.temporary = False              # the first place is a hole too, as in the sketch
        page._activate("Positions")
        page._changed()
        return _stay(page, bar, IN_PART)
    page._write()
    if "Invalid" in obj.State:
        return _stay(page, bar, simplefeature.why_failed(obj))
    try:
        new = obj.Positions is None
        sketch = make_sketch(obj) if new else obj.Positions
        doc.recompute()
    except Exception as error:
        _log("sketch", error)
        return _stay(page, bar, str(error))
    edit = page.session or holesession.Edit(obj, page.before, reopen)
    page.leave()
    spec = {"kind": advancedhole.ADVANCED_HOLE.title, "diameters": sorted({row["diameter"] for row in page.near or page.far})}
    QtCore.QTimer.singleShot(0, lambda: edit.live() and edit.open(sketch, spec, new))


def reopen(obj):
    import FreeCADGui as Gui
    Gui.getDocument(obj.Document.Name).setEdit(obj.Name)
