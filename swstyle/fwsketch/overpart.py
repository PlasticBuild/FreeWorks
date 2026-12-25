# SPDX-License-Identifier: LGPL-2.1-or-later
"""The sketch being edited is drawn over the part, as SolidWorks draws it.

FreeCAD draws it among the part's faces: whatever lies inside the part or behind it is hidden, so a sketch on a plane
through the middle of a part cannot be seen at all, nor its dimensions. Here

- the points and curves get the nearest slice of the view's depth: they stay in order among themselves, and no face of
  the part comes in front of them;
- the dimensions and relation symbols are drawn after the part, in FreeCAD's own node for that (So3DAnnotation): a
  dimension label sets the depth for its lines itself, so a slice does not reach it;
- a Section View does not cut the open sketch, nor what a sketch tool draws: they are drawn once more ahead of its
  cutting plane.

FwSketchOverPart (Mod/Sketcher/General), on by default.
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

PARAM = "FwSketchOverPart"
NODE = "SWSketchOverPart"
UNCUT = "SWSketchUncut"
SLICE = 0.02            # of the view's depth: FreeCAD keeps 24 bits, so a sketch still has 300,000 steps


def _params():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/Sketcher/General")


def enabled():
    return _params().GetBool(PARAM, True)


def _name(node):
    return node.getName().getString()


def _children(node):
    return [node.getChild(k) for k in range(node.getNumChildren())]


def _edit_root(scene):
    """(the node FreeCAD draws the open sketch in, the node that holds it), or (None, None)."""
    from pivy import coin
    find = coin.SoSearchAction()
    find.setName("Sketch_EditRoot")
    find.setSearchingAll(True)
    find.apply(scene)
    path = find.getPath()                   # gone with find: only its nodes may be handed on
    return (None, None) if path is None else (path.getTail(), path.getNodeFromTail(1))


def _in_front(edit_root, on):
    """The points and curves: the nearest slice of the depth. The labels: after the part."""
    from pivy import coin
    ours = edit_root.getNumChildren() > 0 and _name(edit_root.getChild(0)) == NODE
    if on == ours:
        return
    kind = coin.SoType.fromName("So3DAnnotation")
    for k, holder in enumerate(_children(edit_root)):
        inner = _children(holder) if hasattr(holder, "getNumChildren") else []
        if not any(_name(n) == "ConstraintGroup" for n in inner) or (on and not kind.canCreateInstance()):
            continue
        new = kind.createInstance() if on else coin.SoAnnotation()
        for n in inner:
            new.addChild(n)
        edit_root.replaceChild(k, new)
        break
    if on:
        depth = coin.SoDepthBuffer()
        depth.setName(NODE)
        depth.range.setValue(0.0, SLICE)
        edit_root.insertChild(depth, 0)
    else:
        edit_root.removeChild(0)


def _cut_at(scene):
    """Where in the scene a Section View's cutting plane stands, or -1."""
    from ..sectionview import CLIP_NAME
    return next((k for k, n in enumerate(_children(scene)) if _name(n) == CLIP_NAME), -1)


def _uncut(scene, on):
    """The open sketch once more, ahead of the cutting plane of a Section View."""
    from pivy import coin
    for k in reversed([k for k, n in enumerate(_children(scene)) if _name(n) == UNCUT]):
        scene.removeChild(k)
    at = _cut_at(scene) if on else -1
    root, holder = _edit_root(scene) if at >= 0 else (None, None)
    if root is None:
        return
    again = coin.SoSeparator()
    again.setName(UNCUT)
    for node in _children(holder):
        if _name(node) == "EditingTransform":
            again.addChild(node)
    again.addChild(root)
    scene.insertChild(again, at)


def apply(view):
    """The open sketch of the view in front of the part, or among its faces when the setting is off."""
    scene = view.getSceneGraph()
    _uncut(scene, False)
    root, _holder = _edit_root(scene)
    if root is not None:
        _in_front(root, enabled())
        _uncut(scene, enabled())


def add(view, node):
    """Adds what a sketch tool draws over everything (an SoAnnotation) to the view: ahead of a Section View's cutting
    plane, which cuts all that comes after it."""
    scene = view.getSceneGraph()
    at = _cut_at(scene) if enabled() else -1
    if at < 0:
        scene.addChild(node)
    else:
        scene.insertChild(node, at)


def refresh(view=None):
    """After a Section View came or went, a sketch opened, or the setting changed."""
    try:
        if view is not None:
            return apply(view)
        for name in App.listDocuments():
            gdoc = Gui.getDocument(name)
            if gdoc.getInEdit() is not None:
                for v in gdoc.mdiViewsOfType("Gui::View3DInventor"):
                    apply(v)
    except Exception as _fw_err:
        _fw_log("fwsketch/overpart.py:refresh", _fw_err)


class _Observer:
    def slotInEdit(self, provider):
        try:
            if provider.Object.TypeId == "Sketcher::SketchObject":
                refresh()
                QtCore.QTimer.singleShot(0, refresh)       # the view takes the nodes over after this
        except Exception as _fw_err:
            _fw_log("fwsketch/overpart.py:edit", _fw_err)

    def slotResetEdit(self, provider):
        try:
            if provider.Object.TypeId == "Sketcher::SketchObject":
                for view in provider.Object.ViewObject.Document.mdiViewsOfType("Gui::View3DInventor"):
                    _uncut(view.getSceneGraph(), False)
        except Exception as _fw_err:
            _fw_log("fwsketch/overpart.py:closed", _fw_err)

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
