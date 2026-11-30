# SPDX-License-Identifier: LGPL-2.1-or-later
"""Large models: while the view turns, pans or zooms, one merged copy of the big parts is drawn instead.

Coin draws every part on its own: a 10 000-part satellite turned at 2-3 frames a second, in stock FreeCAD
as here, and leaving the small parts out (dynlod.py) does not reach parts seen through an App::Link to
another document. Here, for a document showing more than MIN_SHAPES shapes, the triangles FreeCAD has
already made for each shape bigger than MIN_SIZE are gathered, while the view is idle and a slice at a
time, into one mesh per colour; when the view starts to move the render manager draws that proxy (the
camera node is shared, so the navigation is FreeCAD's own) and the real scene comes back when it stops.
The proxy is kept for the documents' generation (docgen.py). Preference: Mod/FreeWorks/ProxyWhileMoving.
"""

import time

import FreeCAD as App
import FreeCADGui as Gui

MIN_SHAPES = 3000       # shapes shown before a document counts as large
MIN_SIZE = 80.0         # mm: parts smaller than this (fasteners and the like) are left out of the proxy
SLICE_S = 0.04          # s of building per idle tick
TICK_MS = 120
MAX_TRIS = 2500000      # triangles in the proxy: 7 million drew at 12 frames a second on an M-series Mac
STOP_MS = 150           # the view is still this long after the last release or wheel step: the real scene back

_state = {"doc": None, "gen": None, "queue": None, "parts": {}, "proxy": None, "root": None, "rm": None,
          "moving": False, "timer": None, "stop": None, "pressed": False}
stats = {"built": 0, "tris": 0, "build_s": 0.0, "swaps": 0}


def _fw_log(site, err):
    try:
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def enabled():
    import sys
    from . import paths
    return paths.params().GetBool("ProxyWhileMoving", sys.platform == "darwin")    # tried on macOS first


# --------------------------------------------------------------------------- building
def _find(node, type_name):
    from pivy import coin
    search = coin.SoSearchAction()
    search.setType(coin.SoType.fromName(type_name))
    search.setInterest(coin.SoSearchAction.FIRST)
    search.apply(node)
    path = search.getPath()
    return path.getTail() if path is not None else None


def _part_mesh(obj, outer):
    """(colour, points N x 3, normals N x 3 or None, triangles M x 3) of one shown shape in world axes, else None."""
    import numpy as np
    vo = obj.ViewObject
    root = vo.RootNode
    coords = _find(root, "SoCoordinate3")
    faces = _find(root, "SoBrepFaceSet")
    if coords is None or faces is None:
        return None
    pts = np.array([v.getValue() for v in coords.point.getValues()], dtype=np.float32)
    idx = np.array(faces.coordIndex.getValues(), dtype=np.int32)
    if not len(pts) or len(idx) < 4:
        return None
    tris = idx.reshape(-1, 4)[:, :3] if len(idx) % 4 == 0 and (idx[3::4] == -1).all() else None
    if tris is None:
        return None
    normals = None
    nnode = _find(root, "SoNormal")
    if nnode is not None and nnode.vector.getNum() == len(pts):
        normals = np.array([v.getValue() for v in nnode.vector.getValues()], dtype=np.float32)
    place = obj.getGlobalPlacement()
    if outer is not None:
        place = outer.multiply(place)
    m = np.array(place.toMatrix().A, dtype=np.float64).reshape(4, 4)
    pts = (pts.astype(np.float64) @ m[:3, :3].T + m[:3, 3]).astype(np.float32)
    if normals is not None:
        normals = (normals.astype(np.float64) @ m[:3, :3].T).astype(np.float32)
    try:
        c = vo.ShapeAppearance[0].DiffuseColor
        colour = (round(c[0], 2), round(c[1], 2), round(c[2], 2))
    except Exception:
        colour = (0.8, 0.8, 0.8)
    return colour, pts, normals, tris


_CONTAINERS = ("App::Part", "App::DocumentObjectGroup", "App::Origin", "App::Line", "App::Plane", "App::Point",
               "App::LinkGroup", "Spreadsheet::Sheet")


def _shown(obj):
    try:
        return obj.ViewObject is not None and bool(obj.ViewObject.Visibility)
    except Exception:
        return False


def _diagonal(obj, outer):
    """The shape's box diagonal in mm (placement does not change it, the outer link's neither)."""
    try:
        b = obj.Shape.BoundBox
        return b.DiagonalLength if b.isValid() else 0.0
    except Exception:
        return 0.0


def _parents_shown(obj, memo):
    """Every part or group the object sits in is shown too (a hidden App::Part hides what is in it, though each
    object in it keeps its own Visibility)."""
    key = (obj.Document.Name, obj.Name)
    if key in memo:
        return memo[key]
    memo[key] = True            # against a cycle
    ok = True
    for parent in obj.InList:
        if parent.TypeId in ("App::Part", "App::DocumentObjectGroup", "App::LinkGroup") and \
                obj in (getattr(parent, "Group", None) or ()):
            ok = _shown(parent) and _parents_shown(parent, memo)
            break
    memo[key] = ok
    return ok


_MEMO = {}


def _walk(objects, outer, out, seen):
    for obj in objects:
        key = (obj.Document.Name, obj.Name)
        if key in seen or obj.TypeId in _CONTAINERS or not _shown(obj) or not _parents_shown(obj, _MEMO):
            continue
        seen.add(key)
        if obj.TypeId == "App::Link":
            linked = obj.getLinkedObject(True)
            if linked is not None and linked.TypeId in _CONTAINERS:
                place = obj.getGlobalPlacement() if hasattr(obj, "getGlobalPlacement") else obj.Placement
                inner = [o for o in linked.OutListRecursive if o.TypeId not in _CONTAINERS]
                _walk(inner, place if outer is None else outer.multiply(place), out, seen)
            continue        # a link to a single shape: left to the real scene (rare in large models)
        if hasattr(obj, "Shape") and obj.isDerivedFrom("Part::Feature"):
            out.append((obj, outer, _diagonal(obj, outer)))


def shown_shapes(doc):
    """[(object, outer link placement or None, box diagonal)] of what doc shows, links to parts or groups of other
    documents followed (kept for the documents' generation)."""
    from . import docgen

    def collect():
        _MEMO.clear()
        out = []
        _walk(doc.Objects, None, out, set())
        return out
    return collect()


def _start_building(doc):
    from . import docgen
    try:
        shapes = shown_shapes(doc)
    except Exception as error:
        _fw_log("lodproxy.py:shapes", error)
        return
    # the biggest parts first (the queue is taken from its end), until MAX_TRIS triangles are gathered
    big = sorted((s for s in shapes if s[2] >= MIN_SIZE), key=lambda s: s[2])
    queue = [] if len(shapes) < MIN_SHAPES else [(o, outer) for o, outer, d in big]
    _state.update(doc=doc.Name, gen=docgen.shape_generation(), queue=queue, parts={}, proxy=None)
    stats.update(built=0, tris=0, build_s=0.0)


def _build_slice():
    queue = _state["queue"]
    t0 = time.monotonic()
    while queue and time.monotonic() - t0 < SLICE_S:
        obj, outer = queue.pop()
        try:
            mesh = _part_mesh(obj, outer)
        except Exception as error:
            _fw_log("lodproxy.py:mesh", error)
            mesh = None
        if mesh is not None:
            _state["parts"].setdefault(mesh[0], []).append(mesh[1:])
            stats["built"] += 1
            stats["tris"] += len(mesh[3])
            if stats["tris"] >= MAX_TRIS:
                del queue[:]            # the rest are the smaller parts: left out while the view moves
    stats["build_s"] += time.monotonic() - t0
    if not queue and _state["proxy"] is None and _state["parts"]:
        _state["proxy"] = _merge(_state["parts"])
        _state["parts"] = {}


def _merge(parts):
    """One SoSeparator: per colour a material, the points, normals and an indexed face set."""
    import numpy as np
    from pivy import coin
    sep = coin.SoSeparator()
    sep.setName("FWProxyWhileMoving")
    hints = coin.SoShapeHints()
    hints.vertexOrdering = coin.SoShapeHints.COUNTERCLOCKWISE
    hints.shapeType = coin.SoShapeHints.UNKNOWN_SHAPE_TYPE
    sep.addChild(hints)
    for colour, meshes in parts.items():
        group = coin.SoSeparator()
        mat = coin.SoMaterial()
        mat.diffuseColor.setValue(*colour)
        group.addChild(mat)
        offset = 0
        allp, alln, allt, have_normals = [], [], [], True
        for pts, normals, tris in meshes:
            allp.append(pts)
            alln.append(normals)
            have_normals = have_normals and normals is not None
            allt.append(tris + offset)
            offset += len(pts)
        pts = np.concatenate(allp)
        tris = np.concatenate(allt)
        c3 = coin.SoCoordinate3()
        c3.point.setValues(0, len(pts), pts.tolist())
        group.addChild(c3)
        if have_normals:
            nn = coin.SoNormal()
            normals = np.concatenate(alln)
            nn.vector.setValues(0, len(normals), normals.tolist())
            group.addChild(nn)
            nb = coin.SoNormalBinding()
            nb.value = coin.SoNormalBinding.PER_VERTEX_INDEXED
            group.addChild(nb)
        faces = coin.SoIndexedFaceSet()
        flat = np.hstack([tris, np.full((len(tris), 1), -1, dtype=np.int32)]).ravel()
        faces.coordIndex.setValues(0, len(flat), flat.tolist())
        group.addChild(faces)
        sep.addChild(group)
    return sep


def _view_doc():
    """The document of the view in front (App.ActiveDocument can be another one, opened hidden for a link)."""
    try:
        gdoc = Gui.ActiveDocument
        return gdoc.Document if gdoc is not None else None
    except Exception:
        return App.ActiveDocument


def _tick():
    """Idle: (re)build the proxy of the active document a slice at a time."""
    if not enabled() or _state["moving"]:
        return
    try:
        from . import docgen
        if docgen.interacting():
            return
        doc = _view_doc()
        if doc is None:
            return
        if _state["doc"] != doc.Name or _state["gen"] != docgen.shape_generation():
            _start_building(doc)
            return
        if _state["queue"] or (_state["proxy"] is None and _state["parts"]):
            _build_slice()
    except Exception as error:
        _fw_log("lodproxy.py:tick", error)


# --------------------------------------------------------------------------- swapping
def _render_manager():
    view = Gui.ActiveDocument.ActiveView if Gui.ActiveDocument is not None else None
    if view is None or not hasattr(view, "getViewer"):
        return None
    return view.getViewer().getSoRenderManager()


def _model_slot(rm, view):
    """(parent group, index) of the view providers' root in the render manager's scene: the proxy takes that
    place while the view moves, so the lights, the background and the camera stay FreeCAD's own."""
    from pivy import coin
    search = coin.SoSearchAction()
    search.setNode(view.getSceneGraph())
    search.setSearchingAll(True)
    search.apply(rm.getSceneGraph())
    path = search.getPath()
    if path is None or path.getLength() < 2:
        return None, -1
    parent = path.getNodeFromTail(1)
    return parent, path.getIndexFromTail(0)


def start():
    from . import docgen
    if _state["moving"] or not enabled() or _state["proxy"] is None:
        return False
    doc = _view_doc()
    if doc is None or doc.Name != _state["doc"] or _state["gen"] != docgen.shape_generation():
        return False
    try:
        view = Gui.ActiveDocument.ActiveView
        rm = _render_manager()
        if rm is None:
            return False
        parent, index = _model_slot(rm, view)
        if parent is None:
            return False
        model = parent.getChild(index)
        model.ref()                     # kept alive while it is out of the scene
        from pivy import coin
        stand_in = coin.SoSeparator()
        for i in range(min(model.getNumChildren(), 6)):
            # the add-on's scene background lives at the head of the model's root: it stays behind the proxy
            child = model.getChild(i)
            if child.getName().getString().startswith("SWScene"):
                stand_in.addChild(child)
        stand_in.addChild(_state["proxy"])
        parent.replaceChild(index, stand_in)
    except Exception as error:
        _fw_log("lodproxy.py:start", error)
        return False
    _state.update(moving=True, root=(parent, index, model), rm=rm)
    stats["swaps"] += 1
    return True


def stop():
    if not _state["moving"]:
        return
    _state["moving"] = False
    slot, rm = _state["root"], _state["rm"]
    _state.update(rm=None, root=None)
    try:
        if slot is not None:
            parent, index, model = slot
            parent.replaceChild(index, model)
            model.unref()
        if rm is not None:
            rm.scheduleRedraw()
    except Exception as error:
        _fw_log("lodproxy.py:stop", error)


def _later_stop(ms):
    from PySide import QtCore
    if _state["stop"] is None:
        _state["stop"] = QtCore.QTimer()
        _state["stop"].setSingleShot(True)
        _state["stop"].timeout.connect(stop)
    _state["stop"].start(ms)


def _event(obj, event):
    """A turning or panning drag (middle, or right where it turns) or a wheel / trackpad step swaps the proxy in."""
    from PySide import QtCore
    try:
        if not obj.inherits("QOpenGLWidget"):
            return False
        QE = QtCore.QEvent
        t = event.type()
        if t == QE.MouseButtonPress:
            _state["pressed"] = True
        elif t == QE.MouseMove:
            if _state["pressed"] and not _state["moving"]:
                from . import dynlod
                if event.buttons() & dynlod._turn_buttons():
                    start()
        elif t == QE.MouseButtonRelease:
            _state["pressed"] = False
            if _state["moving"]:
                _later_stop(STOP_MS)
        elif t in (QE.Wheel, QE.NativeGesture):
            if start() or _state["moving"]:
                _later_stop(400)
    except Exception as error:
        _fw_log("lodproxy.py:event", error)
    return False


def install():
    from PySide import QtCore, QtWidgets
    if _state["timer"] is not None:
        return
    timer = QtCore.QTimer(QtWidgets.QApplication.instance())
    timer.setInterval(TICK_MS)
    timer.timeout.connect(_tick)
    timer.start()
    _state["timer"] = timer
    from . import events
    events.register("lodproxy", (QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseMove,
                                 QtCore.QEvent.MouseButtonRelease, QtCore.QEvent.Wheel,
                                 QtCore.QEvent.NativeGesture), _event)
