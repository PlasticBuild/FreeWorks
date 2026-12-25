# SPDX-License-Identifier: LGPL-2.1-or-later
"""A closed sketch shows its lines only, as in SolidWorks.

FreeCAD fills the closed areas of a sketch that is shown but not being edited. The fill lies over the part and takes the
clicks meant for the face behind it: Split Line, Extruded Cut or a new sketch on that face got the sketch instead. Here
the fill is neither drawn nor picked. The sketch itself is unchanged (its Make Internals property too), and the regions
of the Selected Contours box are found and shaded without it. While a sketch is edited, Shaded Sketch Contours shades it.

FwSketchLinesOnly (Mod/Sketcher/General), on by default.
"""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore

PARAM = "FwSketchLinesOnly"
NODE = "SWSketchFill"


def _params():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/Sketcher/General")


def enabled():
    return _params().GetBool(PARAM, True)


def _holders(root):
    """The nodes that hold a fill of the sketch, or ours around it."""
    from pivy import coin
    kind = coin.SoType.fromName("SoSketchFaces")
    if kind.isBad():
        return []
    find = coin.SoSearchAction()
    find.setType(kind)
    find.setInterest(coin.SoSearchAction.ALL)
    find.setSearchingAll(True)
    find.apply(root)
    paths = find.getPaths()
    out = []
    for k in range(paths.getLength()):
        if paths[k].getLength() > 1:
            out.append((paths[k].getNodeFromTail(1), paths[k].getTail()))
    return out


def apply(provider):
    """Hides the fill of one sketch, or gives it back when the setting is off."""
    from pivy import coin
    on = enabled()
    for holder, fill in _holders(provider.RootNode):
        ours = holder.getName().getString() == NODE
        if on and not ours:
            # FreeCAD switches the node above on again whenever the sketch is shown
            cover = coin.SoSwitch()
            cover.setName(NODE)
            cover.whichChild = coin.SO_SWITCH_NONE
            cover.addChild(fill)
            holder.replaceChild(fill, cover)
        elif ours:
            holder.whichChild = coin.SO_SWITCH_NONE if on else coin.SO_SWITCH_ALL


def _is_sketch(obj):
    return obj.isDerivedFrom("Sketcher::SketchObject")


def refresh():
    for doc in App.listDocuments().values():
        for obj in doc.Objects:
            try:
                if _is_sketch(obj):
                    apply(obj.ViewObject)
            except Exception as _fw_err:
                _fw_log("sketchfill.py:refresh", _fw_err)


class _Observer:
    def slotCreatedObject(self, provider):
        try:
            if _is_sketch(provider.Object):
                apply(provider)
        except Exception as _fw_err:
            _fw_log("sketchfill.py:created", _fw_err)

    def onChange(self, _group, key):
        if key == PARAM:
            QtCore.QTimer.singleShot(0, refresh)


_observer = None


def start():
    """Safe to call more than once."""
    global _observer
    if _observer is None:
        _observer = (_Observer(), _params())
        Gui.addDocumentObserver(_observer[0])
        _observer[1].Attach(_observer[0])
        refresh()
