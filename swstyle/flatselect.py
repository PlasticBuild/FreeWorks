# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' picked-face fill: one flat blue, whatever the angle.

FreeCAD adds its selection colour to the face's own lit colour, so a picked face got lighter or
darker as the view turned (owner, 11-09: "the orange/blue fill changes shade with the viewing angle,
SolidWorks does not"). Here every picked face gets an unlit copy of its own triangles in
SolidWorks' blue (#0093fd, our SolidWorks: a picked face reads 0,147,253 all over), drawn at the
face's depth so the model's lit fill behind it loses the depth test while its edges, drawn later
at the same depth, still show. The triangles are the ones FreeCAD already made for the face (a
coarse tessellate() returns the mesh in place), so the copy lies exactly on the face.

A picked model edge is drawn the same way in the same blue, a little wider than the model's lines
(FreeCAD lights it into a darker blue, 10,118,244), pulled a hair towards the viewer so it wins
over the black model edge it lies on while edges behind the part stay hidden. A part or feature
picked in the tree fills all its faces, as SolidWorks does. The fill sits just in front of the
model's own faces (polygon offset 0.5 against their 1), so the model's edges stay drawn on it.
The colours are SolidWorks' own settings, read from our SolidWorks colour scheme (Blue Highlight):
a picked face is Options > Colors > Selected Face, Shaded (#0080FF, Mod/FreeWorks SelectedFaceShaded),
shown as SolidWorks shows it, lifted by its shading to 0,168,255 on screen (our own SolidWorks 2026
recording, video-study ati-desktop-1722 f003); a picked edge is Selected Item 1 (#53A9FF, View
SelectionColor), drawn as set, like SolidWorks' lines.

Off in sketch edit (the sketcher draws its own selection) and above MAX_FACES picked faces.
Param FlatSelection (default on).

A part or feature picked whole (in the tree) is drawn as SolidWorks draws it (shot 14, SolidWorks 2024
Trimetric): shaded cyan that keeps the part's shape, top #34d2ff, front #0093fd, side #00aefd, with
the part's edges, hidden ones too, as thin light lines on top. The fill is lit by the view's own
lights: SolidWorks' picked tones sit on one straight line against its unpicked tones (G 210/147/174 vs
184/83/125), so they are the same lighting with a brighter, bluer material. Param WholePickShadedSW
(default on; off = the flat fill above). FreeCAD 26.3+ with look-053's view lights only (the material is
fitted to them): earlier FreeCAD and LightsLockedToModel keep the flat fill.
"""
from . import editobj

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeWorks %s: %s\n" % (site, err))
    except Exception:
        return


import math

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore

from . import paths

SETTING = "FlatSelection"
COLOUR = (0.0, 168 / 255.0, 1.0)      # when the setting cannot be read
VIEW = "User parameter:BaseApp/Preferences/View"
FACE_SETTING = "SelectedFaceShaded"   # Mod/FreeWorks: SolidWorks' Selected Face, Shaded
FACE_DEFAULT = 0x0080FFFF
SHADE_LIFT = 168 / 128.0              # SolidWorks shows its #0080FF picked face as 0,168,255
FILL_OFFSET = 0.5       # the model's faces sit at polygon offset 1: the fill sits in between
# (FreeCAD 1.1 draws the faces at factor 0.2, units 1: a fill at 0.5 / 0.5 sat BEHIND a face seen at a
# slant and never showed; the fill now takes half the model's own offset, read from the scene)
EDGE_WIDTH = 2.5        # picked edge width in pixels
EDGE_DEPTH = 0.9999     # depth range of the edge lines: a hair in front of the model's edges
MAX_FACES = 300
WHOLE_SETTING = "WholePickShadedSW"
# Fitted on a Trimetric plate against shot 14 under FreeWorks' camera headlight: the front face gets no
# direct light (as the unpicked front, #51535f = ambient only), side and top get 0.28 and 0.67 of it.
WHOLE_DIFFUSE = (0.0, 0.376, 0.0)
WHOLE_AMBIENT = (0.0, 0.0, 0.0)
WHOLE_EMISSIVE = (0.0, 0.576, 1.0)
WHOLE_EDGE = (0x40 / 255.0, 0xa8 / 255.0, 0xf6 / 255.0)   # shot 14: hidden edges show as light lines
WHOLE_EDGE_WIDTH = 1.0
COARSE = 1e6            # tessellate() keeps a finer mesh already on the face: FreeCAD's own


def enabled():
    try:
        return paths.params().GetBool(SETTING, True)
    except Exception:
        return True


def whole_shaded():
    """Whole picks shaded: the setting, on the 26.3 renderer with look-053's view-following lights (the
    material is fitted to them). Earlier FreeCAD and LightsLockedToModel keep the flat fill."""
    try:
        if not paths.params().GetBool(WHOLE_SETTING, True):
            return False
        if tuple(map(int, App.Version()[:2])) < (26, 3):
            return False
        from . import style
        return not style.model_lights()
    except Exception:
        return False


def _is_whole(key):
    """A face of a part or feature picked whole: its pick names no sub-element."""
    try:
        return key[2].rsplit(".", 1)[-1] == ""
    except Exception:
        return False


def _rgb(packed):
    return ((packed >> 24) & 255) / 255.0, ((packed >> 16) & 255) / 255.0, ((packed >> 8) & 255) / 255.0


def selected_colour():
    """A picked face on screen: Selected Face, Shaded, lifted as SolidWorks' shading lifts it."""
    try:
        packed = paths.params().GetUnsigned(FACE_SETTING, FACE_DEFAULT)
        return tuple(min(1.0, c * SHADE_LIFT) for c in _rgb(packed))
    except Exception:
        return COLOUR


def edge_colour():
    """A picked edge: Options > Colors > Selected Item 1 (View SelectionColor), as set."""
    try:
        return _rgb(App.ParamGet(VIEW).GetUnsigned("SelectionColor", 0x53A9FFFF))
    except Exception:
        return COLOUR


def _in_sketch():
    try:
        gdoc = Gui.ActiveDocument
        edit = gdoc.getInEdit() if gdoc is not None else None
        return edit is not None and editobj.type_id(edit).startswith("Sketcher::")
    except Exception:
        return False


def _suppressed_pick(obj, sub):
    """The picked item (the body's feature a tree pick names, "Body" + "Cylinder.") is suppressed."""
    try:
        target = obj.getSubObject(sub, retType=1) if sub else obj
        return bool(getattr(target if target is not None else obj, "Suppressed", False))
    except Exception:
        return False


_MESHES = {}        # (doc, object, sub, face index) -> (object's own shape, face box, (points, triangles))


def _box_of(face):
    b = face.BoundBox
    return (b.XMin, b.YMin, b.ZMin, b.XMax, b.YMax, b.ZMax)


def _view_mesh():
    """(deviation, angle) FreeCAD's view meshes a part with."""
    prefs = App.ParamGet("User parameter:BaseApp/Preferences/Mod/Part")
    return prefs.GetFloat("MeshDeviation", 0.2), math.radians(max(1.0, prefs.GetFloat("MeshAngularDeflection", 28.65)))


def _bare(face):
    """The view never meshed this face well: a part's face picked through its component can have FreeCAD's Body mesh
    (four corners a circle, filletpm.py BODY_MESH) or none, and a round face was coloured as a square."""
    turns = 0
    for edge in face.Edges:
        curve = edge.Curve
        if type(curve).__name__ == "Circle":
            turns += max(1, int(edge.Length / curve.Radius / 0.6))      # the view's own mesh has a corner every 0.5 rad or less
    return face.countTriangles() < turns


def _inside(face):
    """The mesh of this round face is coarser than the view's: the fill would lie inside the face, and of a component
    picked whole the round faces stayed pale."""
    if type(face.Surface).__name__ not in ("Cylinder", "Cone", "Toroid", "Sphere"):
        return False
    first, last = face.ParameterRange[:2]
    return face.countTriangles() < 3.2 * (last - first) / _view_mesh()[1]      # the view: 4, two rows of corners twice in the angle


def _fine(face):
    """The face's mesh as the view makes it, on a copy: with the same corners the fill lies on the face everywhere."""
    import MeshPart
    deviation, angle = _view_mesh()
    box = face.BoundBox
    points, triangles = MeshPart.meshFromShape(
        Shape=face.copy(True, False), LinearDeflection=max(1e-4, deviation * (box.XLength + box.YLength + box.ZLength) / 100.0),
        AngularDeflection=angle, Relative=False).Topology
    return points, triangles


def _mesh(face, key=None, owner=None):
    """face.tessellate(COARSE), kept per picked face: vd108 (11-20) a click on a 200-feature part re-meshed the
    picked faces on every selection poll (1000 tessellate calls, 3 s for five clicks). Part.getShape hands back a
    new copy each call (new hash), so the key is where the face came from; the object's own shape (held, so its
    address stays its own) and the face's box confirm nothing moved or changed."""
    hit = _MESHES.get(key) if key is not None else None
    if hit is not None and owner is not None:
        try:
            if hit[0].isSame(owner) and max(abs(a - b) for a, b in zip(hit[1], _box_of(face))) < 1e-7:
                return hit[2]
        except Exception as _fw_err:
            _fw_log("flatselect.py:meshkey", _fw_err)
    mesh = None
    try:
        if _inside(face):
            mesh = _fine(face)
        elif _bare(face):
            face.writeInventor(Mode=2, Deviation=0.2, Angle=0.14)       # meshes it in place
    except Exception as _fw_err:
        _fw_log("flatselect.py:bare", _fw_err)
    if mesh is None or not mesh[1]:
        mesh = face.tessellate(COARSE)
    if key is not None and owner is not None:
        if len(_MESHES) > 1200:
            _MESHES.clear()
        _MESHES[key] = (owner, _box_of(face), mesh)
    return mesh


def _own_shape(obj):
    try:
        shape = obj.Shape
        return None if shape.isNull() else shape
    except Exception:
        return None


def _picked_faces(edges=None, wholes=None):
    """(doc name, world-space face, cache key, object's own shape) for each picked face, at most MAX_FACES + 1. A part or feature
    picked whole (a tree pick) gives all its faces. Picked edges go to the list `edges`, if given."""
    import Part
    out = []
    for doc in App.listDocuments().values():
        try:
            picks = Gui.Selection.getSelectionEx(doc.Name, 0)
        except Exception:
            continue
        for sel in picks:
            obj = sel.Object
            try:
                vo = getattr(obj, "ViewObject", None)
                if vo is not None and not vo.Visibility:
                    continue
            except Exception:
                pass
            for sub in (sel.SubElementNames or ("",)):
                leaf = sub.rsplit(".", 1)[-1]
                if leaf.startswith("Edge") and edges is not None:
                    try:
                        edge = Part.getShape(obj, sub, needSubElement=True)
                        if edge is not None and not edge.isNull() and edge.ShapeType == "Edge":
                            edges.append((doc.Name, edge))
                    except Exception as _fw_err:
                        _fw_log("flatselect.py:edge", _fw_err)
                    continue
                if leaf == "":
                    if _suppressed_pick(obj, sub):
                        continue                # SolidWorks: a suppressed feature picked in the tree lights nothing
                    try:
                        whole = Part.getShape(obj, sub)
                    except Exception as _fw_err:
                        _fw_log("flatselect.py:whole", _fw_err)
                        continue
                    if whole is None or whole.isNull() or not (whole.Solids or whole.Shells):
                        continue                # planes, sketches, axes keep their own looks
                    if len(out) + len(whole.Faces) > MAX_FACES:
                        continue                # too big: FreeCAD's own look
                    own = _own_shape(obj)
                    if wholes is not None:
                        wholes.append((doc.Name, whole))
                    out.extend((doc.Name, f, (doc.Name, obj.Name, sub, i), own) for i, f in enumerate(whole.Faces))
                    continue
                if not leaf.startswith("Face"):
                    continue
                try:
                    face = Part.getShape(obj, sub, needSubElement=True)
                except Exception as _fw_err:
                    _fw_log("flatselect.py:shape", _fw_err)
                    continue
                if face is not None and not face.isNull() and face.ShapeType == "Face":
                    out.append((doc.Name, face, (doc.Name, obj.Name, sub, 0), _own_shape(obj)))
                if len(out) > MAX_FACES:
                    return out
    return out


def _boss_tones(faces):
    """Two flat blues for a whole circular first Pad in the Light scene.

    Keep individual face picks and custom colors uniform. The wall stays
    distinguishable from the ends without changing color as the camera turns.
    """
    if len(faces) != 3:
        return {}
    try:
        doc, _, key, _ = faces[0]
        if key[2].split(".")[-1] or any(k[:3] != key[:3] for _, _, k, _ in faces):
            return {}
        obj = App.getDocument(doc).getObject(key[1])
        if key[2]:
            obj = obj.getSubObject(key[2], retType=1)
        if getattr(obj, "TypeId", "") != "PartDesign::Pad" or obj.BaseFeature is not None:
            return {}
        from . import style
        if style.current_theme() != "Light" or paths.params().GetUnsigned(FACE_SETTING, FACE_DEFAULT) != FACE_DEFAULT:
            return {}
        kinds = {k: type(f.Surface).__name__ for _, f, k, _ in faces}
        if list(kinds.values()).count("Plane") != 2 or "Cylinder" not in kinds.values():
            return {}
        return {k: (0., (187 if surface == "Cylinder" else 147) / 255., 1.)
                for k, surface in kinds.items()}
    except Exception as error:
        _fw_log("flatselect.py:boss", error)
        return {}


def _cut_tones(faces):
    """Keep the floor and wall separate on a single circular blind Cut row."""
    if len(faces) != 2:
        return {}
    try:
        from . import featuredimshow as dims, style
        if (not dims._cut_row or style.current_theme() != "Light"
                or paths.params().GetUnsigned(FACE_SETTING, FACE_DEFAULT) != FACE_DEFAULT):
            return {}
        picks = Gui.Selection.getSelectionEx()
        if len(picks) != 1:
            return {}
        obj = picks[0].Object
        key = (obj.Document.Name, obj.Name, frozenset(picks[0].SubElementNames))
        if key != dims._cut_row or not dims._round_cut(obj):
            return {}
        kinds = {k: type(f.Surface).__name__ for _, f, k, _ in faces}
        if set(kinds.values()) != {"Plane", "Cylinder"}:
            return {}
        return {k: (0., (187 if surface == "Cylinder" else 147) / 255., 1.)
                for k, surface in kinds.items()}
    except Exception as error:
        _fw_log("flatselect.py:cut", error)
        return {}


class _Observer:
    def __init__(self, owner):
        self.owner = owner

    def addSelection(self, *args):
        self.owner.later()

    def removeSelection(self, *args):
        self.owner.later()

    def setSelection(self, *args):
        self.owner.later()

    def clearSelection(self, *args):
        self.owner.later()


class FlatSelection(QtCore.QObject):
    """The shell owns one; it follows FreeCAD's selection."""

    def __init__(self, shell):
        super().__init__(shell.window)
        self.shell = shell
        try:
            own = paths.params()
            if own.GetUnsigned(FACE_SETTING, 0) == 0:
                own.SetUnsigned(FACE_SETTING, FACE_DEFAULT)     # shown in Options > Colors
        except Exception as _fw_err:
            _fw_log("flatselect.py:default", _fw_err)
        self.nodes = []             # (root, node)
        self.drawn = 0              # faces drawn by the last update (checks)
        self._timer = QtCore.QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(0)
        self._timer.timeout.connect(self.update)
        self.observer = _Observer(self)
        try:
            Gui.Selection.addObserver(self.observer)
        except Exception as _fw_err:
            _fw_log("flatselect.py:observer", _fw_err)
        # a recompute rebuilds the face's mesh: draw again when the document changes
        self._poll = QtCore.QTimer(self)
        self._poll.setInterval(400)
        self._poll.timeout.connect(self._check)
        self._poll.start()
        self._stamp = None
        from . import scenestamp
        scenestamp.install()
        scenestamp.MOVED.append(self._parts_moved)

    def later(self):
        self._timer.start()

    def _parts_moved(self):
        """A component moved, as in a mate's preview: the blue goes with it at once, also while the poll rests."""
        if self.nodes:
            self.later()

    def _check(self):
        if not self.nodes and not self._stamp:
            return
        stamp = self._state()
        if stamp != self._stamp:
            self.update()

    @staticmethod
    def _state():
        """What was picked, and the scene stamp for a recompute. The picked object's shape hash was
        here: an assembly builds a new compound of every part each time it is asked, so the hash
        moved at each poll and the highlight was redrawn (the whole view with it) every 0.4 s; 3 to 4
        draws a click on a 300-part assembly against stock's 1 (vd120, 11-21)."""
        try:
            from . import scenestamp
            gen = scenestamp.generation()
        except Exception:
            gen = None
        out = []
        for doc in App.listDocuments().values():
            try:
                for sel in Gui.Selection.getSelectionEx(doc.Name, 0):
                    if gen is None:
                        out.append((doc.Name, sel.Object.Name, tuple(sel.SubElementNames),
                                    str(getattr(sel.Object, "Shape", None) and sel.Object.Shape.hashCode())))
                    else:
                        out.append((doc.Name, sel.Object.Name, tuple(sel.SubElementNames)))
            except Exception:
                continue
        return tuple(out) + (_in_sketch(), gen)

    def clear(self):
        for root, node in self.nodes:
            try:
                root.removeChild(node)
            except Exception as _fw_err:
                _fw_log("flatselect.py:remove", _fw_err)
        self.nodes = []

    _OFFSET = {}

    def _kept_offset(self, view, doc_name):
        """_fill_offset, kept while the scene stamp stays put: searching every node of a 300-part
        assembly took 60 ms at each pick (vd122, 11-21)."""
        root = view.getSceneGraph()
        try:
            from . import scenestamp
            gen = scenestamp.generation()
        except Exception:
            gen = None
        key = (doc_name, gen)
        if gen is None:
            return self._fill_offset(root)
        got = self._OFFSET.get("v")
        if got is not None and got[0] == key:
            return got[1]
        value = self._fill_offset(root)
        self._OFFSET["v"] = (key, value)
        return value

    @staticmethod
    def _fill_offset(root):
        """(factor, units) half way between the model's faces (their polygon offset, the smallest
        found in the view's scene) and its edges (no offset), so the fill shows at any slant while the
        edges stay drawn over it."""
        from pivy import coin
        factor, units = 2 * FILL_OFFSET, 2 * FILL_OFFSET
        try:
            sa = coin.SoSearchAction()
            sa.setType(coin.SoPolygonOffset.getClassTypeId())
            sa.setInterest(coin.SoSearchAction.ALL)
            sa.apply(root)
            paths = sa.getPaths()
            for i in range(paths.getLength()):
                node = paths[i].getTail()
                f, u = node.factor.getValue(), node.units.getValue()
                if node.on.getValue() and f > 0 and u > 0 and node.getName().getString() != "SWFlatSelectionOffset":
                    factor, units = min(factor, f), min(units, u)
        except Exception as _fw_err:
            _fw_log("flatselect.py:offset", _fw_err)
        return 0.5 * factor, 0.5 * units

    def update(self):
        self.clear()
        self.drawn = 0
        self._stamp = self._state()
        if not enabled() or _in_sketch():
            return
        edges = []
        wholes = []
        faces = _picked_faces(edges, wholes)
        if len(faces) > MAX_FACES:
            faces = []
            wholes = []
        if not faces and not edges:
            return
        from pivy import coin
        by_doc = {}
        from . import measure
        highlight = measure.picked_rgb() if measure.current() is not None else None
        shaded = not highlight and whole_shaded()
        if not shaded:
            wholes = []
        tones = {} if highlight else _boss_tones(faces) or _cut_tones(faces)
        lit_by_doc = {}
        for name, face, key, own in faces:
            try:
                points, triangles = _mesh(face, key, own)
            except Exception as _fw_err:
                _fw_log("flatselect.py:mesh", _fw_err)
                continue
            if triangles and shaded and _is_whole(key):
                lit_by_doc.setdefault(name, []).append((points, triangles))
                by_doc.setdefault(name, [])
            elif triangles:
                by_doc.setdefault(name, []).append((points, triangles, tones.get(key)))
        outline_by_doc = {}
        for name, shape in wholes:
            for edge in shape.Edges:
                try:
                    box = edge.BoundBox
                    pts = edge.discretize(Deflection=max(1e-4, (box.XLength + box.YLength + box.ZLength) / 3000.0))
                except Exception as _fw_err:
                    _fw_log("flatselect.py:outline", _fw_err)
                    continue
                if len(pts) > 1:
                    outline_by_doc.setdefault(name, []).append(pts)
        lines_by_doc = {}
        for name, edge in edges:
            try:
                box = edge.BoundBox
                pts = edge.discretize(Deflection=max(1e-4, (box.XLength + box.YLength + box.ZLength) / 3000.0))
            except Exception as _fw_err:
                _fw_log("flatselect.py:line", _fw_err)
                continue
            if len(pts) > 1:
                lines_by_doc.setdefault(name, []).append(pts)
        for name in lines_by_doc:
            by_doc.setdefault(name, [])
        for name, meshes in by_doc.items():
            try:
                gdoc = Gui.getDocument(name)
                views = [v for v in gdoc.mdiViewsOfType("Gui::View3DInventor")] if gdoc is not None else []
            except Exception:
                views = []
            if not views:
                continue
            node = coin.SoSeparator()
            node.setName("SWFlatSelection")
            pick = coin.SoPickStyle()
            pick.style = coin.SoPickStyle.UNPICKABLE
            light = coin.SoLightModel()
            light.model = coin.SoLightModel.BASE_COLOR
            colour = coin.SoBaseColor()
            colour.rgb.setValue(*(highlight or selected_colour()))
            hints = coin.SoShapeHints()
            hints.vertexOrdering = coin.SoShapeHints.UNKNOWN_ORDERING
            coords = coin.SoCoordinate3()
            faceset = coin.SoIndexedFaceSet()
            points, index = [], []
            colors, indices = [], []
            for pts, tris, tone in meshes:
                if tone is not None:
                    indices.extend([len(colors)] * len(tris))
                    colors.append(tone)
                base = len(points)
                points.extend((p.x, p.y, p.z) for p in pts)
                for a, b, c in tris:
                    index.extend((base + a, base + b, base + c, -1))
            for child in (pick, light, colour):
                node.addChild(child)
            lit = lit_by_doc.get(name)
            if lit:
                node.addChild(self._lit_fill(lit, views[0], name))
            outline = outline_by_doc.get(name)
            if outline:
                node.addChild(self._outline(outline))
            if index:
                fill = coin.SoSeparator()
                offset = coin.SoPolygonOffset()
                offset.setName("SWFlatSelectionOffset")
                try:
                    factor, units = self._kept_offset(views[0], name)
                except Exception:
                    factor, units = FILL_OFFSET, FILL_OFFSET
                offset.factor = factor
                offset.units = units
                coords.point.setValues(0, len(points), points)
                faceset.coordIndex.setValues(0, len(index), index)
                if colors and len(colors) == len(meshes):
                    binding = coin.SoMaterialBinding()
                    binding.value = coin.SoMaterialBinding.PER_FACE_INDEXED
                    palette = coin.SoBaseColor()
                    palette.setName("FWSelectedCut" if len(faces) == 2 else "FWSelectedBoss")
                    palette.rgb.setValues(0, len(colors), colors)
                    faceset.materialIndex.setValues(0, len(indices), indices)
                    fill.addChild(binding)
                    fill.addChild(palette)
                for child in (offset, hints, coords, faceset):
                    fill.addChild(child)
                node.addChild(fill)
            strips = lines_by_doc.get(name, [])
            if strips:
                lines = coin.SoSeparator()
                ecol = coin.SoBaseColor()
                ecol.rgb.setValue(*(highlight or edge_colour()))
                lines.addChild(ecol)
                draw = coin.SoDrawStyle()
                try:
                    draw.lineWidth = EDGE_WIDTH * self.shell.window.devicePixelRatioF()
                except Exception:
                    draw.lineWidth = EDGE_WIDTH
                depth = coin.SoDepthBuffer()
                depth.range.setValue(0.0, EDGE_DEPTH)
                lcoords = coin.SoCoordinate3()
                flat = [(p.x, p.y, p.z) for pts in strips for p in pts]
                lcoords.point.setValues(0, len(flat), flat)
                lineset = coin.SoLineSet()
                lineset.numVertices.setValues(0, len(strips), [len(pts) for pts in strips])
                for child in (draw, depth, lcoords, lineset):
                    lines.addChild(child)
                node.addChild(lines)
            for view in views:
                try:
                    root = view.getSceneGraph()
                    root.addChild(node)
                    self.nodes.append((root, node))
                except Exception as _fw_err:
                    _fw_log("flatselect.py:add", _fw_err)
            self.drawn += len(meshes) + len(strips) + len(lit or ())

    def _lit_fill(self, meshes, view, doc_name):
        """The whole pick's faces, lit by the view's lights in SolidWorks' picked-body material."""
        from pivy import coin
        sep = coin.SoSeparator()
        sep.setName("SWWholePickShaded")
        model = coin.SoLightModel()
        model.model = coin.SoLightModel.PHONG
        mat = coin.SoMaterial()
        mat.diffuseColor.setValue(*WHOLE_DIFFUSE)
        mat.ambientColor.setValue(*WHOLE_AMBIENT)
        mat.emissiveColor.setValue(*WHOLE_EMISSIVE)
        mat.specularColor.setValue(0.0, 0.0, 0.0)
        hints = coin.SoShapeHints()
        hints.vertexOrdering = coin.SoShapeHints.COUNTERCLOCKWISE
        hints.shapeType = coin.SoShapeHints.UNKNOWN_SHAPE_TYPE      # lit from both sides
        hints.creaseAngle = 0.6
        offset = coin.SoPolygonOffset()
        offset.setName("SWFlatSelectionOffset")
        try:
            factor, units = self._kept_offset(view, doc_name)
        except Exception:
            factor, units = FILL_OFFSET, FILL_OFFSET
        offset.factor = factor
        offset.units = units
        points, index = [], []
        for pts, tris in meshes:
            base = len(points)
            points.extend((p.x, p.y, p.z) for p in pts)
            for a, b, c in tris:
                index.extend((base + a, base + b, base + c, -1))
        coords = coin.SoCoordinate3()
        coords.point.setValues(0, len(points), points)
        faceset = coin.SoIndexedFaceSet()
        faceset.coordIndex.setValues(0, len(index), index)
        for child in (model, mat, offset, hints, coords, faceset):
            sep.addChild(child)
        return sep

    def _outline(self, strips):
        """Every edge of the whole pick as a light line: the seen ones at the model's own line width,
        so its dark edges are covered (shot 14 shows none), hidden ones thin, on top of everything."""
        from pivy import coin
        try:
            ratio = self.shell.window.devicePixelRatioF()
        except Exception:
            ratio = 1.0
        try:
            model_width = float(App.ParamGet(VIEW).GetInt("DefaultShapeLineWidth", 2))
        except Exception:
            model_width = 2.0
        sep = coin.SoSeparator()
        sep.setName("SWWholePickEdges")
        model = coin.SoLightModel()
        model.model = coin.SoLightModel.BASE_COLOR
        col = coin.SoBaseColor()
        col.rgb.setValue(*WHOLE_EDGE)
        flat = [(p.x, p.y, p.z) for pts in strips for p in pts]
        lcoords = coin.SoCoordinate3()
        lcoords.point.setValues(0, len(flat), flat)
        for child in (model, col, lcoords):
            sep.addChild(child)
        for width, seen in ((max(model_width, WHOLE_EDGE_WIDTH), True), (WHOLE_EDGE_WIDTH, False)):
            part = coin.SoSeparator()
            draw = coin.SoDrawStyle()
            draw.lineWidth = width * ratio
            depth = coin.SoDepthBuffer()
            if seen:
                depth.range.setValue(0.0, EDGE_DEPTH)    # a hair in front of the model's own edges
            else:
                depth.test = False
                depth.write = False
            lineset = coin.SoLineSet()
            lineset.numVertices.setValues(0, len(strips), [len(pts) for pts in strips])
            for child in (draw, depth, lineset):
                part.addChild(child)
            sep.addChild(part)
        return sep

    def remove(self):
        from . import scenestamp
        if self._parts_moved in scenestamp.MOVED:
            scenestamp.MOVED.remove(self._parts_moved)
        self.clear()
        self._timer.stop()
        self._poll.stop()
        try:
            Gui.Selection.removeObserver(self.observer)
        except Exception as _fw_err:
            _fw_log("flatselect.py:observer-off", _fw_err)
