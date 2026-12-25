# SPDX-License-Identifier: LGPL-2.1-or-later
"""Is the sketch item FreeCAD names as "under the pointer" still there?

When the pointer leaves a sketch item, FreeCAD's sketcher puts the highlight out but does not tell
Gui.Selection, which goes on naming that item until the pointer meets another one (26.3, also without
FreeWorks). The sketch tools ask Gui.Selection what was clicked: a click on a part's edge gave a dimension
to the axis the pointer had crossed on its way, a right-click on an empty place the menu of a line.

    note(event)          from the sketch tools' event filter (appevents.py): the pointer's place; a press
                         first drops an item that was left behind
    drop(sketch, sub)    True when the pointer has left sub; Gui.Selection then names nothing any more

In doubt an item counts as still there: without a mouse event, with the pointer outside the 3D view,
or while a button is down (a drag goes on with the item it began on)."""

import math

import FreeCAD as App
import FreeCADGui as Gui
import Part
from PySide import QtCore

_VIEW = "User parameter:BaseApp/Preferences/View"
_PRESSES = (QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseButtonDblClick)
MOUSE = frozenset(_PRESSES + (QtCore.QEvent.MouseMove, QtCore.QEvent.MouseButtonRelease))
_MARGIN = 7.0           # pixels past the pick radius: half of a thick line or a point's marker
_at = [None]            # the last mouse event: its global position,
_down = [False]         # and whether a button was down after it

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def note(event):
    try:
        try:
            _at[0] = event.globalPosition().toPoint()
        except AttributeError:
            _at[0] = event.globalPos()
        was_down, _down[0] = _down[0], event.buttons() != QtCore.Qt.NoButton
        if event.type() in _PRESSES and not was_down:
            _down[0] = False
            try:
                _drop_at_press()
            finally:
                _down[0] = True
    except Exception as _fw_err:
        _fw_log("fwsketch/leftbehind.py:note", _fw_err)


def _drop_at_press():
    pre = Gui.Selection.getPreselection()
    if not pre.ObjectName:
        return
    gdoc = Gui.ActiveDocument
    vp = gdoc.getInEdit() if gdoc is not None else None
    sketch = getattr(vp, "Object", None)
    if sketch is not None and sketch.isDerivedFrom("Sketcher::SketchObject"):
        from .toolbase import preselected_subs
        preselected_subs(sketch)


def drop(sketch, sub):
    if _down[0] or _at[0] is None:
        return False
    try:
        if not _gone(sketch, sub):
            return False
        Gui.Selection.clearPreselection()
        return True
    except Exception as _fw_err:
        _fw_log("fwsketch/leftbehind.py:drop", _fw_err)
        return False


def _gone(sketch, sub):
    if sub.startswith("Constraint"):
        return _label_dark(sketch, int(sub[len("Constraint"):]) - 1)
    from .placepick import edited_in
    from .toolbase import ViewMath
    gdoc = edited_in(sketch)
    if gdoc is None:
        return False
    look = ViewMath()
    look.setup_view(gdoc, sketch)
    if not look.viewport.rect().contains(look.viewport.mapFromGlobal(_at[0])):
        return False
    x, y = look.event_pixel(_at[0])
    here, right, up = (look.plane_point(*q) for q in ((x, y), (x + 10, y), (x, y + 10)))
    if here is None or right is None or up is None:
        return False
    away = _distance(sketch, sub, App.Vector(here[0], here[1], 0))
    if away is None:
        return False
    # sketch units per pixel, in the direction the view shortens most: a sketch seen at an angle
    a, b, c, d = right[0] - here[0], right[1] - here[1], up[0] - here[0], up[1] - here[1]
    squares, area = a * a + b * b + c * c + d * d, a * d - b * c
    pixel = math.sqrt((squares + math.sqrt(max(squares * squares - 4 * area * area, 0.0))) / 2) / 10 * look.ratio
    radius = App.ParamGet(_VIEW).GetFloat("PickRadius", 5.0)
    return away > (radius + _MARGIN) * pixel


def _distance(sketch, sub, at):
    """From point at (sketch coordinates) to the item, or None when it cannot be told."""
    if sub == "RootPoint":
        return at.Length
    if sub == "H_Axis":
        return abs(at.y)
    if sub == "V_Axis":
        return abs(at.x)
    if sub.startswith("Vertex"):
        return (sketch.getPoint(*sketch.getGeoVertexIndex(int(sub[6:]) - 1)) - at).Length
    if sub.startswith("ExternalEdge"):
        curve = sketch.ExternalGeo[int(sub[12:]) + 1]       # the first two are the axes
    elif sub.startswith("Edge"):
        curve = sketch.Geometry[int(sub[4:]) - 1]
    else:
        return None
    if isinstance(curve, Part.Point):
        return (App.Vector(curve.X, curve.Y, curve.Z) - at).Length
    if isinstance(curve, Part.Circle):
        return abs((at - curve.Center).Length - curve.Radius)
    return curve.toShape().distToShape(Part.Vertex(at))[0]


def _label_dark(sketch, index):
    """A dimension reaches far beyond its value, so its colour tells: the sketcher lights it while the pointer
    is on it. (A relation's sign has no colour to read, and a picked dimension keeps the picked colour.)"""
    from .dimension import _label_node
    node = _label_node(index)
    if node is None or any(s.Object == sketch and "Constraint%d" % (index + 1) in s.SubElementNames
                           for s in Gui.Selection.getSelectionEx(sketch.Document.Name)):
        return False
    packed = App.ParamGet(_VIEW).GetUnsigned("HighlightColor", 0xE1E114FF)
    lit = [((packed >> shift) & 255) / 255.0 for shift in (24, 16, 8)]
    return any(abs(p - q) > 0.01 for p, q in zip(node.textColor.getValue().getValue(), lit))
