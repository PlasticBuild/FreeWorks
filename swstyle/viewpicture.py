# SPDX-License-Identifier: LGPL-2.1-or-later
"""Pictures of the 3D view that look like the view.

view.saveImage of FreeCAD 26.3 draws only the model's own node (SoFCUnifiedSelection). What stands beside that node in
view.getSceneGraph() is left out: the viewer's ambient light, so the picture is much darker than the screen, and all
that FreeWorks puts there, such as the Section View, the scene behind the model, cosmetic threads, silhouette edges and
simulation plots. In older versions getSceneGraph() is the model's node itself, and nothing is missing.

save() lends those nodes to the model's node, in the same order, while the picture is made. Every picture of a 3D view
goes through it. Switch Mod/FreeWorks PicturesAsShown (default on).
"""
import FreeCAD as App

SWITCH = "PicturesAsShown"


def _fw_log(site, err):
    try:
        App.Console.PrintLog("FreeWorks %s: %s: %s\n" % (site, type(err).__name__, err))
    except Exception:
        pass


def _model_place(scene):
    """The place in the scene of the node saveImage draws, or -1 where that is the whole scene."""
    for i in range(scene.getNumChildren()):
        if scene.getChild(i).getTypeId().getName().getString() == "SoFCUnifiedSelection":
            return i
    return -1


def _ambient(node):
    """The viewer's ambient light: it stands in a group, together with a light that saveImage draws itself."""
    from pivy import coin
    kind = coin.SoEnvironment.getClassTypeId()
    if node.isOfType(coin.SoGroup.getClassTypeId()) and not node.isOfType(coin.SoSeparator.getClassTypeId()):
        for i in range(node.getNumChildren()):
            if node.getChild(i).isOfType(kind):
                return node.getChild(i)
    return node if node.isOfType(kind) else None


def _missing(scene, at, backdrop):
    """What saveImage leaves out: (the ambient light, the nodes before the model, the nodes after it)."""
    from . import scenebg
    behind = (scenebg.NAME, scenebg.PHOTO_NAME)
    light, before, after = [], [], []
    for i in range(scene.getNumChildren()):
        node = scene.getChild(i)
        ambient = _ambient(node) if i < at else None
        if ambient is not None:
            light.append(ambient)
        elif i != at and (backdrop or node.getName().getString() not in behind):
            (before if i < at else after).append(node)
    return light, before, after


def _holder(node, model):
    """(the group inside node that has the model's node, its place there), or None."""
    from pivy import coin
    search = coin.SoSearchAction()
    search.setSearchingAll(True)
    search.setInterest(coin.SoSearchAction.FIRST)
    search.setNode(model)
    search.apply(node)
    path = search.getPath()         # gone together with the search
    return None if path is None else (path.getNodeFromTail(1), path.getIndexFromTail(0))


def _stand_in(nodes, model, out):
    """A node lent to the model's node must not hold it, or drawing would never end: Cartoon draws the model once more
    for its outlines. There a group with the same content takes its place: out gets (parent, place, model) to put back."""
    from pivy import coin
    inner = None
    for node in nodes:
        holder = _holder(node, model)
        while holder is not None:
            if inner is None:
                inner = coin.SoGroup()
                for i in range(model.getNumChildren()):
                    inner.addChild(model.getChild(i))
            parent, place = holder
            parent.replaceChild(place, inner)
            out.append((parent, place, model))
            holder = _holder(node, model)


def _ink(nodes, out):
    """Lines that are light for a dark view are dark on white paper: out gets (field, colour) to put back."""
    from pivy import coin
    from . import hlv
    inks = ((hlv.DARK_EDGE, hlv.BLACK), (hlv.DARK_HIDDEN, hlv.GREY))
    for node in nodes:
        for kind, names in ((coin.SoMaterial, ("diffuseColor", "emissiveColor")), (coin.SoBaseColor, ("rgb",))):
            search = coin.SoSearchAction()
            search.setSearchingAll(True)
            search.setInterest(coin.SoSearchAction.ALL)
            search.setType(kind.getClassTypeId())
            search.apply(node)
            paths = search.getPaths()
            for i in range(paths.getLength()):
                tail = paths[i].getTail()
                for name in names:
                    field = getattr(tail, name)
                    if field.getNum() != 1:
                        continue
                    old = tuple(field[0].getValue())
                    for light, dark in inks:
                        if max(abs(a - b) for a, b in zip(old, light)) < 0.002:
                            out.append((field, old))
                            field.setValue(*dark)


def save(view, path, width, height, background="Current", first=()):
    """view.saveImage, with all that the view shows. The scene behind the model is in it only with the background
    "Current". first: nodes for this picture alone, which change how all the rest is drawn."""
    if background == "Transparent":
        _save_clear(view, path, width, height, first)
    else:
        _save(view, path, width, height, background, first, background == "White")


def _save_clear(view, path, width, height, first):
    """The picture with nothing behind the model. In FreeCAD's own one everything behind a see-through body is see-through too,
    an opaque part as well, and the body itself is too dark. So the picture is made on white and on black paper: the less a
    pixel differs, the less shows through it."""
    import os
    import shutil
    import tempfile
    from . import pictureout
    folder = tempfile.mkdtemp(prefix="fw-img-")
    try:
        papers = []
        for paper in ("White", "Black"):
            name = os.path.join(folder, paper + ".png")
            _save(view, name, width, height, paper, first, True)
            papers.append(pictureout.read(name))
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    if not pictureout.between(*papers).save(path):
        raise RuntimeError("the picture could not be written")


def _save(view, path, width, height, background, first, on_paper):
    """on_paper: lines that are light for a dark view are drawn dark."""
    model = view.getSceneGraph()
    light, before, after, lines, held = [], [], [], [], []
    lent = added = 0
    try:
        try:
            at = _model_place(model)
            if at >= 0:
                if App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(SWITCH, True):
                    light, before, after = _missing(model, at, background == "Current")
                model = model.getChild(at)
                _stand_in(before + after, model, held)
                if on_paper:
                    _ink(before + after, lines)
        except Exception as _fw_err:
            _fw_log("viewpicture.py:missing", _fw_err)
            before = after = []
        for node in light + list(first) + before:
            model.insertChild(node, lent)
            lent += 1
        for node in after:
            model.addChild(node)
            added += 1
        view.saveImage(path, int(width), int(height), background)
    finally:
        for _i in range(added):
            model.removeChild(model.getNumChildren() - 1)
        for _i in range(lent):
            model.removeChild(0)
        for parent, place, node in reversed(held):
            parent.replaceChild(place, node)
        for field, colour in lines:
            field.setValue(*colour)
