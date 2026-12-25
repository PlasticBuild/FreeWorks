# SPDX-License-Identifier: LGPL-2.1-or-later
"""A dimension or balloon can be picked wherever its text stands, as in SolidWorks.

TechDraw puts a dimension's text into its view's group, and a view that was made later lies above all of that
group with its whole frame, which reaches well past its lines. So the 80 between the front view and the view
below it couldn't be picked, dragged or right-clicked: the view below took the click. While the pointer is over
such a text, or presses there, its view's group is lifted over the other one; it goes back when the pointer
leaves. Nothing is written to the file and nothing moves.

Switch: Preferences parameter "DimensionOnTop" (Mod/FreeWorks/Drawings) = True.
"""

import FreeCAD as App
from PySide import QtCore, QtWidgets

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "DimensionOnTop"
KEY = 73119                     # QGraphicsItem data: the height a lifted group goes back to
LABELS = ("QGIDatumLabel", "QGIBalloonLabel")
OVERLAY = 1e5                   # our own drawn marks lie higher than this and take no clicks

_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def label_at(items):
    """The dimension or balloon text among the items under the pointer, the top one first, else None."""
    for it in items:
        go = it.toGraphicsObject()
        if go is not None and go.metaObject().className().split("::")[-1] in LABELS:
            return it
    return None


def group_of(label, items, scene):
    """The view's group that holds this text. Never parentItem() or topLevelItem(): PySide 6.8 hands the parent to Python then, which
    deletes TechDraw's own item when it lets go of it (FreeCAD ends when the sheet closes)."""
    for among in (items, scene.items()):
        above = [it for it in among if it != label and it.isAncestorOf(label)]
        if above:
            return next((it for it in above if not any(o != it and o.isAncestorOf(it) for o in above)), None)
    return None


def lower(scene):
    """The lifted group back to its height. It is found again in the scene: TechDraw makes its items anew."""
    n = 0
    for it in scene.items():
        z = it.data(KEY)
        if z is not None:
            it.setZValue(float(z))
            it.setData(KEY, None)
            n += 1
    return n


class OnTop:
    def __init__(self):
        self.up = False         # a group is lifted

    def event(self, obj, ev):
        try:
            gv = obj.parent() if isinstance(obj, QtWidgets.QWidget) else None
            if not isinstance(gv, QtWidgets.QGraphicsView) or gv.viewport() is not obj or \
                    not gv.metaObject().className().startswith("TechDrawGui"):
                return False
            if ev.type() == QtCore.QEvent.MouseMove and ev.buttons() != QtCore.Qt.NoButton:
                return False                                    # a drag goes on as it began
            self.look(gv, ev.position().toPoint())
        except Exception as error:
            _fw_log("drawdimontop.py:event", error)
        return False

    def look(self, gv, pos):
        items = gv.items(pos)
        label = label_at(items)
        group = group_of(label, items, gv.scene()) if label is not None else None
        if self.up and (group is None or group.data(KEY) is None):
            lower(gv.scene())
            self.up = False
            items = gv.items(pos) if group is not None else items
        if group is None:
            return
        over = []
        for it in items:                        # the top one first
            if it == group or group.isAncestorOf(it):
                break
            over.append(it)
        heights = [it.zValue() for it in over if not any(o != it and o.isAncestorOf(it) for o in items)]
        above = max((z for z in heights if z < OVERLAY), default=None)
        if above is not None:
            if group.data(KEY) is None:
                group.setData(KEY, group.zValue())
            group.setZValue(above + 0.5)
            self.up = True


_WATCH = OnTop()


def install():
    if not App.ParamGet(PARAM_GROUP).GetBool(PARAM, True):
        return False
    from . import events
    T = QtCore.QEvent
    events.register("drawdimontop", (T.MouseMove, T.MouseButtonPress, T.MouseButtonDblClick), _WATCH.event)
    return True
