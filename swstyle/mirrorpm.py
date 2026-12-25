# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Mirror PropertyManager (Insert > Pattern/Mirror > Mirror).

SolidWorks starts empty: pick the Mirror Face/Plane, then the Features to
Mirror (in the tree, or a face the feature made) or the Bodies to Mirror.
Nothing is mirrored until both are given. FreeCAD's own Mirrored command
mirrors the whole body about the XY plane at once.

This page builds FreeCAD's PartDesign::Mirrored in the active body:
    Mirror Face/Plane  -> MirrorPlane (a flat face, an origin or datum plane)
    Features to Mirror -> Originals (TransformMode "Features")
    Bodies to Mirror   -> TransformMode "Whole shape"
What FreeCAD's Mirrored cannot do swaps in FreeWorks' own Mirror feature (patterns.MIRROR)
while the page is open: Faces to Mirror (a boss's or pocket's faces closed off and mirrored),
a Secondary Mirror Face/Plane, and Geometry pattern off with Up To / Through All features
(made again on the other side). Partial preview draws the copies as a ghost over the part as
it was; Full preview shows the result. Propagate visual properties gives the copies the
originals' colour. The check keeps it as one Undo step, the cross or Esc takes it back.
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
from PySide import QtCore, QtWidgets

try:
    from pivy import coin
except Exception:       # headless
    coin = None

from . import pmboxes, refplane, smcopies, solidbody
from . import simplefeature as sf


def _error_css():
    try:
        from .propertymanager import error_css
        return error_css()
    except Exception as _fw_err:
        _fw_log("mirrorpm.py:51", _fw_err)
        return "color: #c00000;"

UP_TO_KINDS = ("ThroughAll", "UpToFace", "UpToLast", "UpToFirst")
GHOST_YELLOW = (0.98, 0.84, 0.25)

TITLE = "Mirror"


class MirrorError(Exception):
    pass


def is_plane(obj, sub):
    return refplane.kind_of(obj, sub) == "plane"


def is_datum_plane(obj):
    return obj.TypeId in ("App::Plane", "PartDesign::Plane")


def features_of(body):
    """The body's features that can be copied, in order: bosses and cuts, and the sheet metal ones."""
    return [o for o in body.Group if o.isDerivedFrom("PartDesign::Feature")
            and (hasattr(o, "AddSubShape") or smcopies.copied(o))]


def _hole_group(obj):
    """A Hole Wizard feature holding holes on several faces (3D sketch positions, holegroup.py)."""
    try:
        from . import holegroup
        return isinstance(getattr(obj, "Proxy", None), holegroup.HoleGroup)
    except Exception:
        return False


def is_feature(obj, body):
    """A feature the Features to Mirror / Pattern box takes: a solid feature, or a Hole Wizard feature
    with 3D sketch positions, which SolidWorks mirrors and patterns as one feature (Refgeom usage run 11-27:
    it has no shape of its own to add, so the box ignored it)."""
    return obj in features_of(body) or (_hole_group(obj) and obj in body.Group)


def originals(features):
    """What FreeCAD's Mirrored / pattern copies: a Hole Wizard feature stands for its holes."""
    out = []
    for f in features:
        for o in (list(getattr(f, "Holes", []) or []) if _hole_group(f) else [f]):
            if o not in out:
                out.append(o)
    from . import patterns
    return patterns.with_options(out)


def is_pattern(obj, body):
    """A pattern or mirror in the body, FreeCAD's or FreeWorks' own: SolidWorks mirrors and patterns one as a
    feature (FreeCAD's own cannot, so FreeWorks' Mirror and patterns copy all of it)."""
    from . import patterns
    return obj is not None and patterns.is_copier(obj) and obj in body.Group


def picked_feature(body, obj, sub, own=None):
    """The feature a pick in Features to Mirror / Pattern stands for: a feature picked in the tree, else the one
    that made the face, a pattern or mirror for a face of its copies. None for own, the page's feature, and for
    what comes after it (said in the status bar)."""
    feature = None
    if not sub:
        feature = obj if is_feature(obj, body) or is_pattern(obj, body) else None
    elif sub.startswith("Face"):
        feature = copier_of_face(body, obj, sub) or feature_of_face(body, obj, sub)
        if feature is own and own is not None:
            copy_only()
    if feature is None:
        _say_why(body, obj, sub)
    if feature is None or feature is own:
        return None
    group = list(body.Group)
    if own in group and feature in group and group.index(feature) > group.index(own):
        try:
            Gui.getMainWindow().statusBar().showMessage(
                "%s comes after %s. Select something before it." % (feature.Label, own.Label), 4000)
        except Exception as _fw_err:
            _fw_log("mirrorpm.py:later pick", _fw_err)
        return None
    return feature


def _say_why(body, obj, sub):
    """In the status bar: why a sheet metal feature is not taken, a jog or the Base Flange."""
    try:
        if sub:
            from . import contextbar
            obj = contextbar.owner_feature(body.Tip if obj is body else obj, sub)
        if obj in body.Group:
            smcopies.refused(obj)
    except Exception as _fw_err:
        _fw_log("mirrorpm.py:say why", _fw_err)


def _touches(shape, points):
    """Whether one of the points is on a face of shape."""
    import Part
    probes = [(p, Part.Vertex(p)) for p in points]
    for face in shape.Faces:
        box = face.BoundBox
        box.enlarge(1e-4)
        if any(box.isInside(p) and face.distToShape(probe)[0] < 1e-4 for p, probe in probes):
            return True
    return False


def _face_under(feature, points):
    """(feature, its face that most of the points are on), or None."""
    import Part
    best = (0, None)
    for i, face in enumerate(feature.Shape.Faces):
        box = face.BoundBox
        box.enlarge(1e-4)
        on = sum(1 for p in points if box.isInside(p) and face.distToShape(Part.Vertex(p))[0] < 1e-4)
        best = max(best, (on, -i), key=lambda k: k[0])
    return (feature, "Face%d" % (1 - best[1])) if best[0] else None


def copier_of_face(body, obj, sub):
    """The pattern or mirror whose copy a face belongs to, or None: a face of the seed, or of no pattern. The
    names of a copy's faces lead back to the seed, so this goes by the place: the last feature without it."""
    from . import contextbar
    try:
        if obj is body:
            obj = body.Tip
        points = contextbar._samples(obj.Shape.getElement(sub))
        at, seen = obj, set()
        while points and at is not None and at.Name not in seen and at in body.Group:
            seen.add(at.Name)
            base = getattr(at, "BaseFeature", None)
            if base is None or base.Shape.isNull() or not _touches(base.Shape, points):
                return at if is_pattern(at, body) else None
            at = base
    except Exception as _fw_err:
        _fw_log("mirrorpm.py:copier_of_face", _fw_err)
    return None


def feature_of_face(body, obj, sub):
    """The feature that made this face (contextbar's Edit Feature target), else the last
    feature whose added or removed shape holds it."""
    try:
        from . import contextbar
        owner = contextbar.owner_feature(obj, sub)
        if owner is not None and owner in features_of(body) and owner.TypeId != "PartDesign::Mirrored":
            return smcopies.cut_of(owner) if smcopies.is_option(owner) else owner
    except Exception as _fw_err:
        _fw_log("mirrorpm.py:94", _fw_err)
    return _maker_by_tool(body, obj, sub)


def _maker_by_tool(body, obj, sub):
    import Part
    try:
        face = obj.Shape.getElement(sub)
    except Exception:
        return None
    if face.ShapeType != "Face":
        return None
    u0, u1, v0, v1 = face.ParameterRange
    probe = Part.Vertex(face.valueAt((u0 + u1) / 2.0, (v0 + v1) / 2.0))
    if not face.isInside(probe.Point, 1e-6, True):
        probe = Part.Vertex(face.CenterOfMass)
    feats = features_of(body)
    upto = feats.index(obj) + 1 if obj in feats else len(feats)
    best = None
    for f in feats[:upto]:
        if f.TypeId == "PartDesign::Mirrored" or not hasattr(f, "AddSubShape"):
            continue
        tool = f.AddSubShape
        if tool is None or tool.isNull() or not tool.Faces:
            continue
        # a primitive keeps its added shape at its own origin; a sketch-based feature in the body
        placed = tool.copy()
        placed.transformShape(f.Placement.toMatrix())
        for shape in (tool, placed):
            try:
                if any(tf.distToShape(probe)[0] < 1e-6 and type(tf.Surface) is type(face.Surface) for tf in shape.Faces):
                    best = f
                    break
            except Exception:
                continue
    return best


def own_face(body, obj, sub):
    """The face as (feature that made it, its face there): a plane that stays put when later features change."""
    import Part
    feature = feature_of_face(body, obj, sub)
    if feature is None or feature is obj:
        return obj, sub
    face = obj.Shape.getElement(sub)
    probe = Part.Vertex(face.CenterOfMass)
    n = face.normalAt(0, 0)
    for i, f in enumerate(feature.Shape.Faces):
        try:
            if type(f.Surface) is type(face.Surface) and f.distToShape(probe)[0] < 1e-6 \
                    and abs(abs(f.normalAt(0, 0).dot(n)) - 1.0) < 1e-9:
                return feature, "Face%d" % (i + 1)
        except Exception:
            continue
    return obj, sub


def element_before(feature, body, obj, sub):
    """A pick on what an open pattern or mirror page shows, as the same element of the part before the
    feature. The preview is the feature itself, so a second face, a vertex or a body clicked on it named the
    feature as its own input: a loop, and FreeCAD crashed on the next rebuild. None: only the copies have it."""
    if feature is None or not sub or obj is None:
        return obj, sub
    if obj is body and body.Tip is not None:
        obj = body.Tip
    try:
        if obj is not feature and feature not in obj.OutListRecursive:
            return obj, sub
        before = feature.BaseFeature
    except Exception as _fw_err:
        _fw_log("mirrorpm.py:element_before", _fw_err)
        return obj, sub
    if before is None:
        return None
    try:
        at, name = obj, sub
        while name and at is not None and at is not before:
            at, name = at.BaseFeature, sf.base_element(at, name)
        if name and at is before:
            return before, name
        # a face or edge the copies cut into or joined: the one of the feature that made it
        if sub.startswith("Face"):
            from . import contextbar
            points = contextbar._samples(obj.Shape.getElement(sub))
            if not _touches(before.Shape, points):
                return None         # a face of the copies
            made = own_face(body, obj, sub)
            if made[0] is feature or feature in made[0].OutListRecursive:       # made by the Base Flange, or imported
                made = _face_under(before, points)
        elif sub.startswith("Edge"):
            from . import patternpm
            made = patternpm.own_edge(body, obj, sub)
        else:
            return None
        if made is not None and made[0] is not feature and feature not in made[0].OutListRecursive:
            return made
    except Exception as _fw_err:
        _fw_log("mirrorpm.py:element_before", _fw_err)
    return None


def copy_only():
    """Said in the status bar when a pick is on a copy the open page shows."""
    try:
        Gui.getMainWindow().statusBar().showMessage("That belongs to a copy. Select it on the original.", 4000)
    except Exception as _fw_err:
        _fw_log("mirrorpm.py:copy_only", _fw_err)


def body_of_obj(obj):
    try:
        import PartDesignGui  # noqa: F401
    except Exception as _fw_err:
        _fw_log("mirrorpm.py:155", _fw_err)
    for parent in obj.InList:
        if parent.TypeId == "PartDesign::Body":
            return parent
    return None


def free_body(obj, body):
    """A body outside the active PartDesign body that Bodies to Mirror takes whole: a surface body
    (Surface-Loft, Knit ...), an imported solid, or another body. SolidWorks mirrors these as new
    bodies."""
    try:
        if obj is None or obj is body or not hasattr(obj, "Shape") or obj.Shape.isNull() or not obj.Shape.Faces:
            return False
        if obj.TypeId.startswith("Sketcher::") or obj.TypeId in ("App::Plane", "App::Line", "App::Point",
                                                                  "App::Origin", "PartDesign::Plane"):
            return False
        if body is not None and (obj in body.Group or body_of_obj(obj) is body):
            return False
        if obj.TypeId != "PartDesign::Body" and body_of_obj(obj) is not None:
            return False        # a feature of another body: its body is the pick
        return True
    except Exception:
        return False


def check(plane, features, whole, faces=(), solids=()):
    """What is still missing, else None."""
    if plane is None:
        return "Select a face or plane to mirror about."
    if not features and not whole and not faces and not solids:
        return "Select the features, faces or the body to mirror."
    return open_faces(faces)


def say(label, text):
    """Why OK does nothing, in the label at the head of the page. It was written there but stayed hidden."""
    label.setText(text)
    label.setStyleSheet(_error_css())
    label.setProperty("fwSaid", text)
    label.show()

    def scroll():
        try:
            w = label.parentWidget()
            while w is not None and not isinstance(w, QtWidgets.QScrollArea):
                w = w.parentWidget()
            if w is not None:
                w.ensureWidgetVisible(label)
        except RuntimeError:
            pass            # the page closed
    QtCore.QTimer.singleShot(0, scroll)


def no_prompt(label, missing):
    """The page asks for nothing by itself (its blue box waits), but what OK has just said stays while it is still so: a
    refresh right after a pick took it away, and OK looked as if it did nothing."""
    if label.property("fwSaid") != missing or label.text() != missing:
        label.setText("")
        label.setStyleSheet("")
        label.setProperty("fwSaid", None)


def open_faces(picks):
    """What to say while the faces picked for Faces to Pattern or Mirror do not close off a solid, else None."""
    if not picks:
        return None
    from . import patterns
    try:
        faces = [o.Shape.getElement(s) for o, s in picks]
    except Exception:
        return None
    return patterns.open_faces(faces)


def _pocket_wall(seed, mirror):
    """Find the single, unchanged cylindrical seed wall on the final solid."""
    import Part
    from . import filletpm
    if seed is None or seed.TypeId != "PartDesign::Pocket" or seed.BaseFeature is None:
        return None
    base, result, final = seed.BaseFeature.Shape, seed.Shape, mirror.Shape
    if max(s.countElement("Face") for s in (base, result, final)) > 512:
        return None
    walls = [f for f in filletpm.new_faces(base, result) if isinstance(f.Surface, Part.Cylinder)]
    if len(walls) != 1:
        return None
    wall = walls[0]
    centre, area, cyl = wall.CenterOfMass, wall.Area, wall.Surface
    for face in final.Faces:
        other = face.Surface
        if (isinstance(other, Part.Cylinder) and abs(other.Radius - cyl.Radius) < 1.e-6
                and (face.CenterOfMass - centre).Length < 1.e-6
                and other.Axis.cross(cyl.Axis).Length < 1.e-6 and abs(face.Area - area) < 1.e-5):
            rims = [e for e in face.Edges if e.isClosed() and isinstance(e.Curve, Part.Circle)]
            if len(rims) == 2:
                return face, rims
    return None


def _wall_node(body, pair, rgb):
    """Shade only visible wall triangles. Both rim outlines show through the stock."""
    face, rims = pair
    from . import asmincontext
    frame = asmincontext.body_frame(body).toMatrix()
    # An intact cylindrical pocket has matching circular ends. Sample one
    # ring and translate it, keeping the seam aligned even on reversed edges.
    # Retain the trimmed face tessellation for walls pierced by other cuts.
    if len(face.Wires) == 1 and len(face.Edges) == 3:
        rise = rims[1].Curve.Location - rims[0].Curve.Location
        ring = rims[0].discretize(Number=129)
        points = ring + [p + rise for p in ring]
        triangles = [tri for i in range(128) for tri in
                     ((i, i + 1, i + 129), (i + 1, i + 130, i + 129))]
    else:
        points, triangles = face.copy().tessellate(0.01)
    if not triangles:
        return None
    group = coin.SoSeparator()
    group.setName("FWMirrorSource")
    light = coin.SoLightModel()
    light.model = coin.SoLightModel.BASE_COLOR
    color = coin.SoBaseColor()
    color.rgb.setValue(*rgb)
    offset = coin.SoPolygonOffset()
    offset.factor, offset.units = -1.0, -2.0
    coords = coin.SoCoordinate3()
    coords.point.setValues(0, len(points), [tuple(frame.multVec(v)) for v in points])
    mesh = coin.SoIndexedFaceSet()
    ids = [index for i, j, k in triangles for index in (i, j, k, -1)]
    mesh.coordIndex.setValues(0, len(ids), ids)
    lines = coin.SoLineSet()
    lines.numVertices.setValues(0, 2, [65, 65])
    path = coin.SoCoordinate3()
    path.point.setValues(0, 130, [tuple(frame.multVec(v)) for rim in rims for v in rim.discretize(Number=65)])
    depth = coin.SoDepthBuffer()
    depth.function.setValue(coin.SoDepthBuffer.ALWAYS)
    depth.write = False
    for child in (light, color, offset, coords, mesh, depth, path, lines):
        group.addChild(child)
    return group


def source_highlight(mirror, names):
    """A tree pick also marks the original pocket, without selecting the seed."""
    if coin is None:
        return None
    seed = mirror.BaseFeature
    native = mirror.TypeId in ("PartDesign::Mirrored", "PartDesign::PolarPattern")
    features = mirror.Originals if native else mirror.Features
    if list(features) != [seed]:
        return None
    pair = _pocket_wall(seed, mirror)
    if not pair:
        return None
    node = _wall_node(mirror.getParentGeoFeatureGroup(), pair, (1.0, 0.65, 0.92))
    if node is None:
        return None
    import Part
    from . import asmincontext
    frame = asmincontext.body_frame(mirror.getParentGeoFeatureGroup()).toMatrix()
    points = []
    for name in names:
        face = mirror.Shape.getElement(name)
        if isinstance(face.Surface, Part.Cylinder):
            for edge in face.Edges:
                if edge.isClosed() and isinstance(edge.Curve, Part.Circle):
                    points.extend(tuple(frame.multVec(v)) for v in edge.discretize(Number=65))
    if points:
        # At this point the group is in outline mode. The selected wall
        # remains FreeCAD's own selection, with just its rims added here.
        blue = coin.SoBaseColor()
        blue.rgb.setValue(0.35, 0.66, 0.98)
        path = coin.SoCoordinate3()
        path.point.setValues(0, len(points), points)
        lines = coin.SoLineSet()
        count = len(points) // 65
        lines.numVertices.setValues(0, count, [65] * count)
        for child in (blue, path, lines):
            node.addChild(child)
    overlay = _Ghost()
    if overlay.root is not None:
        overlay.source.addChild(node)
        return overlay
    return None


def _meshed(shape):
    """(points, triangles) of a preview, about as fine as FreeCAD draws a part. Shape.tessellate makes twenty times as many:
    fifty bosses with a fillet took 4 seconds at every change of the page."""
    import MeshPart
    try:
        points, triangles = MeshPart.meshFromShape(Shape=shape, LinearDeflection=0.1, AngularDeflection=0.4, Relative=False).Topology
        if triangles:
            return points, triangles
    except Exception as _fw_err:
        _fw_log("mirrorpm.py:_meshed", _fw_err)
    return shape.tessellate(0.1)


class _Ghost:
    """Partial preview: the copies drawn see-through over the part as it was."""

    def __init__(self):
        self.root = None
        self.view = None
        if coin is None:
            return
        try:
            self.view = Gui.ActiveDocument.ActiveView
            self.root = coin.SoSeparator()
            style = coin.SoPickStyle()
            style.style = coin.SoPickStyle.UNPICKABLE
            self.root.addChild(style)
            self.guides = coin.SoSeparator()
            self.guides.setName("FWMirrorPlanes")
            self.root.addChild(self.guides)
            self.source = coin.SoSeparator()
            self.root.addChild(self.source)
            self.body = coin.SoSeparator()
            self.root.addChild(self.body)
            self.view.getSceneGraph().addChild(self.root)
        except Exception:
            self.root = None

    def show(self, shapes, own=False):
        """own: the shapes are only for this, so they can be meshed as they are, and what they share is meshed once."""
        if self.root is None:
            return
        self.source.removeAllChildren()
        self.body.removeAllChildren()
        if not shapes:
            return
        mat = coin.SoMaterial()
        mat.diffuseColor = GHOST_YELLOW
        mat.emissiveColor = (0.3, 0.25, 0.05)
        mat.transparency = 0.5
        hints = coin.SoShapeHints()
        hints.vertexOrdering = coin.SoShapeHints.COUNTERCLOCKWISE
        hints.creaseAngle = 0.5
        self.body.addChild(mat)
        self.body.addChild(hints)
        for shape in shapes:
            try:
                points, triangles = _meshed(shape if own else shape.copy())
            except Exception as _fw_err:
                _fw_log("mirrorpm.py:231", _fw_err)
                continue
            if not triangles:
                continue
            coords = coin.SoCoordinate3()
            coords.point.setValues(0, len(points), [(p.x, p.y, p.z) for p in points])
            faceset = coin.SoIndexedFaceSet()
            index = []
            for a, b, c in triangles:
                index += (a, b, c, -1)
            faceset.coordIndex.setValues(0, len(index), index)
            self.body.addChild(coords)
            self.body.addChild(faceset)

    def shown(self):
        return self.root is not None and self.body.getNumChildren() > 0

    def remove(self):
        if self.root is not None:
            try:
                from . import scenedetach; scenedetach.detach_later(self.view.getSceneGraph(), self.root)   # issue #17: not mid-traversal
            except Exception as _fw_err:
                _fw_log("mirrorpm.py:250", _fw_err)
            self.root = None


class _Escape(QtCore.QObject):
    """Esc in the graphics area is the cross, as in SolidWorks."""

    def __init__(self, panel):
        super().__init__()
        self.panel = panel

    def eventFilter(self, watched, event):
        if not isinstance(event, QtCore.QEvent):
            return False        # a stale PySide wrapper (QLayoutItem etc.) can arrive here
        t = event.type()
        if t in (QtCore.QEvent.KeyPress, QtCore.QEvent.ShortcutOverride) and event.key() == QtCore.Qt.Key_Escape \
                and not (event.modifiers() & (QtCore.Qt.ShiftModifier | QtCore.Qt.ControlModifier | QtCore.Qt.AltModifier)):
            if t == QtCore.QEvent.KeyPress and current() is self.panel:
                QtCore.QTimer.singleShot(0, self.panel.reject)
            return True
        return False


_current = None


def current():
    """The open Mirror PropertyManager, or None."""
    return _current


class _PickBox(QtWidgets.QWidget):
    def __init__(self, panel, key, title, name, height=26, note=None):
        super().__init__()
        self.panel, self.key = panel, key
        self.setWindowTitle(title)
        lay = QtWidgets.QVBoxLayout(self)
        self.list = QtWidgets.QListWidget(self)
        self.list.setObjectName(name)
        self.list.setFixedHeight(height)
        self.list.installEventFilter(self)
        pmboxes.bind(self.list, lambda row, p=panel, k=key: p.remove_item(k, row), lambda p=panel, k=key: p.clear_items(k))
        lay.addWidget(self.list)
        if note:
            label = QtWidgets.QLabel(note, self)
            label.setWordWrap(True)
            label.setEnabled(False)
            lay.addWidget(label)

    def showEvent(self, event):
        super().showEvent(event)
        if self.key == "bodies" and not getattr(self, "_fold_checked", False):
            self._fold_checked = True
            QtCore.QTimer.singleShot(0, self._default_fold)

    def _default_fold(self):
        # 26.3 can expose showHide without the expandable property checked
        # by the page-wide fold helper. Only initialize an empty group once.
        try:
            from . import pmlayout, propertymanager
            if current() is not self.panel or self.list.count() or not self.list.isVisible():
                return
            group = self.parentWidget()
            while group is not None and not group.inherits("QSint::ActionGroup"):
                group = group.parentWidget()
            if group is None or group.property("expandable") is not None:
                return
            key = (TITLE, "Bodies to Mirror")
            if (not propertymanager.FOLDS.get(key, False) and pmlayout._group_open(group)
                    and not propertymanager._settling(group)):
                propertymanager.settle_fold(group)
                pmlayout._show_hide(group)
        except RuntimeError:
            return  # page already closed

    def eventFilter(self, watched, event):
        if not isinstance(event, QtCore.QEvent):
            return False        # a stale PySide wrapper (QLayoutItem etc.) can arrive here
        if event.type() in (QtCore.QEvent.FocusIn, QtCore.QEvent.MouseButtonPress):
            self.panel.active = self.key
            self.panel._show()
        return False

    def fill(self, names, active):
        self.list.clear()
        for n in names:
            self.list.addItem(n)
        pmboxes.mark(self.list, active, need=(self.key == "plane" and not names))


# Session-only display state. Keep no document wrappers or saved properties.
_FULL_PREVIEWS = {}


def _remember_preview(feature, full):
    from . import patterns
    key = patterns._stamp(feature)
    if key is not None:
        _FULL_PREVIEWS.pop(key, None)
        if full:
            _FULL_PREVIEWS[key] = True
            if len(_FULL_PREVIEWS) > 256:
                _FULL_PREVIEWS.pop(next(iter(_FULL_PREVIEWS)))


class MirrorPanel:
    """The task dialog, dressed as SolidWorks' Mirror PropertyManager."""

    def __init__(self, doc, body, picks=(), step=None):
        global _current
        _current = self
        self.doc, self.body = doc, body
        try:
            # Mirror Face/Plane, the second plane and Faces to Mirror take faces: a click by a face's
            # edge stays on the face
            from . import facehover
            facehover.faces_only(self, lambda me: current() is me and me.active in ("plane", "plane2", "faces"))
        except Exception:
            pass
        self.plane = None           # (obj, sub)
        self.ref_seeds = None       # planes / axes / points mirrored too (refpattern), loaded on edit
        self.plane2 = None          # Secondary Mirror Face/Plane
        self.features = []
        self.faces = []             # [(obj, sub)] Faces to Mirror
        self.whole = False
        self.solids = []            # [(obj, sub)] Bodies to Mirror: one solid of a multibody part each
        self.free = []              # Bodies to Mirror outside the active body (surface bodies ...)
        self.free_made = []         # their Part::Mirroring copies
        self.knit_made = []         # Surface-Knit of a surface body and its copy (Knit surfaces)
        self.active = "plane"
        self.mirror = None
        self.before = None
        self.opened = step is not None  # the part's body was made for this page, in the page's step
        self._own_step = step
        self.solid = body.BaseFeature if step is not None else None
        self.ok = False
        self.ghost = _Ghost()
        self.boxes = {
            "plane": _PickBox(self, "plane", "Mirror Face/Plane", "SWMirrorPlane"),
            "plane2": _PickBox(self, "plane2", "Secondary Mirror Face/Plane", "SWMirrorPlane2"),
            "features": _PickBox(self, "features", "Features to Mirror", "SWMirrorFeatures", 56),
            "faces": _PickBox(self, "faces", "Faces to Mirror", "SWMirrorFaces", 44),
            "bodies": _PickBox(self, "bodies", "Bodies to Mirror", "SWMirrorBodies", 26),
        }
        # SolidWorks' Bodies to Mirror options: Merge solids (the copy fuses with the body it came from)
        # and Knit surfaces (a surface body and its copy become one surface)
        bodies_box = self.boxes["bodies"]
        self.merge = QtWidgets.QCheckBox("Merge solids", bodies_box)
        self.merge.setObjectName("SWMirrorMergeSolids")
        self.merge.setChecked(True)
        self.merge.setToolTip("On: the mirrored copy and the original are one body. Off: the copy is a body of its own")
        self.merge.toggled.connect(lambda on: self.update())
        bodies_box.layout().addWidget(self.merge)
        self.knit = QtWidgets.QCheckBox("Knit surfaces", bodies_box)
        self.knit.setObjectName("SWMirrorKnitSurfaces")
        self.knit.setChecked(False)
        self.knit.setToolTip("A surface body and its mirrored copy are knit into one surface")
        self.knit.toggled.connect(lambda on: self.update())
        bodies_box.layout().addWidget(self.knit)
        self.boxes["faces"].list.setToolTip("Click here, then the faces of a boss or a pocket: they are closed off and mirrored")
        self.boxes["plane2"].list.setToolTip("Click here, then a second face or plane: the copies are mirrored about it too")
        first = self.boxes["plane"]
        first.setProperty("swstyle_pm_title", TITLE)
        first.setProperty("swstyle_pm_icon", "FEATURES_MIRROR")
        # SolidWorks has no Message box here: what is missing shows above the first pick box
        self.message = QtWidgets.QLabel("", first)
        self.message.setObjectName("SWMirrorMessage")
        self.message.destroyed.connect(self._page_destroyed)
        self.message.setWordWrap(True)
        first.layout().insertWidget(0, self.message)
        # SolidWorks: Mirror seed only under the secondary plane, greyed until one is picked (pkg125)
        self.seed_only = QtWidgets.QCheckBox("Mirror seed only", self.boxes["plane2"])
        self.seed_only.setObjectName("SWMirrorSeedOnly")
        # The secondary pick enables this option. Keep the prerequisite visible.
        self.seed_only.setProperty("fw_keep_grey", True)
        self.seed_only.setEnabled(False)
        self.seed_only.toggled.connect(lambda on: self.update())
        seed_row = QtWidgets.QHBoxLayout()
        seed_row.setContentsMargins(30, 0, 0, 0)       # in line with the box (SolidWorks 2024)
        seed_row.addWidget(self.seed_only)
        self.boxes["plane2"].layout().addLayout(seed_row)
        options = QtWidgets.QWidget()
        options.setWindowTitle("Options")
        lay = QtWidgets.QVBoxLayout(options)
        m = lay.contentsMargins()
        lay.setContentsMargins(m.left() + 30, m.top(), m.right(), m.bottom())    # in line with the boxes
        self.geometry = QtWidgets.QCheckBox("Geometry Pattern", options)        # SolidWorks' capital P here
        self.geometry.setObjectName("SWMirrorGeometryPattern")
        self.geometry.setChecked(False)
        self.geometry.setToolTip("Copy the features' geometry as it is. Off: Up To / Through All features are made again on the other side.")
        self.geometry.toggled.connect(lambda on: self.update())
        lay.addWidget(self.geometry)
        self.propagate = QtWidgets.QCheckBox("Propagate visual properties", options)
        self.propagate.setObjectName("SWMirrorPropagate")
        self.propagate.setChecked(True)
        self.propagate.setToolTip("The copies take the originals' color")
        self.propagate.toggled.connect(lambda on: self.update())
        lay.addWidget(self.propagate)
        self.full = QtWidgets.QRadioButton("Full preview", options)
        self.full.setObjectName("SWMirrorFullPreview")
        self.partial = QtWidgets.QRadioButton("Partial preview", options)
        self.partial.setObjectName("SWMirrorPartialPreview")
        self.partial.setChecked(True)
        self.full.setToolTip("Show the result")
        self.partial.setToolTip("Show the copies see-through over the part as it is")
        self.partial.toggled.connect(lambda on: self._preview())
        lay.addWidget(self.full)
        lay.addWidget(self.partial)
        self.form = [self.boxes["plane"], self.boxes["plane2"], self.boxes["features"], self.boxes["faces"],
                     self.boxes["bodies"], options]
        self.scope_page = self._scope_page()
        if self.scope_page is not None:
            self.form.append(self.scope_page)
        for obj, sub in picks:
            self._add(obj, sub)
        if self.plane is None:
            self.active = "plane"       # SolidWorks: the empty Mirror Face/Plane box takes the next pick
        self.update()
        Gui.Selection.clearSelection()
        Gui.Selection.addObserver(self)
        self._views = []
        self._esc = _Escape(self)
        try:
            # stock FreeCAD 1.1: findChildren(QOpenGLWidget) finds nothing from Python
            for w in [v for v in Gui.getMainWindow().findChildren(QtWidgets.QWidget) if v.inherits("QOpenGLWidget")]:
                w.installEventFilter(self._esc)
                self._views.append(w)
        except Exception as _fw_err:
            _fw_log("mirrorpm.py:423", _fw_err)

    # --- picks
    def addSelection(self, doc, name, sub, pnt):
        from . import freezebar
        if freezebar.selecting():
            return
        if doc != self.doc.Name:
            return
        try:
            self.message.objectName()
        except RuntimeError:
            # the page was closed without OK or Cancel: let go of the selection
            QtCore.QTimer.singleShot(0, lambda: Gui.Selection.removeObserver(self))
            return
        obj = self.doc.getObject(name)
        if obj is None:
            return
        obj, sub = refplane.resolve(obj, sub)
        from . import safe_later as _sl; _sl.later(0, lambda: self._picked(obj, sub), self, "message")

    def _picked(self, obj, sub):
        try:
            Gui.Selection.clearSelection()
        except Exception as _fw_err:
            _fw_log("mirrorpm.py:439", _fw_err)
        try:
            self.message.objectName()
        except RuntimeError:
            return              # the page closed before the pick came through
        self._add(obj, sub)
        self.update()

    def _part_shape(self):
        """The part before the mirror (the solids a Bodies to Mirror pick is found on)."""
        shape_of = self.before if self.mirror is not None and self.before is not None else self.body.Tip
        return shape_of.Shape if shape_of is not None else self.body.Shape

    def _solid_of(self, obj, sub):
        """The index of the solid of the part the pick is on, or None."""
        from .patternscope import body_of
        try:
            element = obj.Shape.getElement(sub)
            solids = self._part_shape().Solids
        except Exception:
            return None
        return body_of(solids, element)

    def _add_solid(self, obj, sub):
        """A pick in Bodies to Mirror: the body it is on (one solid of a multibody part), or the whole
        part when it has one body (SolidWorks takes bodies in this box, never features)."""
        if obj is self.mirror or body_of_obj(obj) is not self.body:
            return False
        i = self._solid_of(obj, sub)
        if i is None:
            return False
        if len(self._part_shape().Solids) < 2:
            self.whole = not self.whole
            self.solids = []
            return True
        same = [p for p in self.solids if self._solid_of(*p) == i]
        if same:
            self.solids.remove(same[0])     # a second pick takes it out, as in SolidWorks
        else:
            self.solids.append((obj, sub))
            self.whole = False
        return True

    def _add(self, obj, sub):
        obj, sub = refplane.resolve(obj, sub or "")
        if self.mirror is not None and sub:
            found = element_before(self.mirror, self.body, obj, sub)
            if found is None and (self.active != "features" or feature_of_face(self.body, obj, sub) is None):
                copy_only()
                return
            obj, sub = found or (obj, sub)
        if self.active in ("plane", "plane2") and sub and is_plane(obj, sub) and body_of_obj(obj) is not self.body:
            dr = getattr(refplane, "datum_ref", None)    # a face of another moved body: where it is
            if dr is not None:
                obj, sub = dr(obj, sub, self.body)
        if self.active == "bodies" and sub and self.plane is not None and not is_datum_plane(obj) \
                and self._add_solid(obj, sub):
            return
        if free_body(obj, self.body) and not (self.active in ("plane", "plane2") and sub and is_plane(obj, sub)):
            if obj in self.free:
                self.free.remove(obj)       # a second pick takes it out, as in SolidWorks
            else:
                self.free.append(obj)
            self.active = "plane" if self.plane is None else "bodies"
            return
        if obj.TypeId == "PartDesign::Body":
            if obj is self.body:
                self.whole = not self.whole
                if self.whole:
                    self.features = []
                self.active = "plane" if self.plane is None else "bodies"
            return
        from . import refpattern
        if self.active == "features" and self.plane is not None and refpattern.is_datum(obj) and \
                self.plane != (obj, "") and self.plane2 != (obj, "") and \
                not (self.mirror is not None and obj in (getattr(self.mirror, refpattern.COPIES, None) or [])):
            # SolidWorks mirrors reference geometry too: a plane, axis or point in Features to Mirror
            seeds = self._ref_seeds()
            if obj in seeds:
                seeds.remove(obj)
            else:
                seeds.append(obj)
            return
        if is_datum_plane(obj):
            if self.active == "plane2" and self.plane is not None:
                self.plane2 = None if self.plane2 == (obj, "") else (obj, "")
                return
            self.plane = None if self.plane == (obj, "") else (obj, "")
            self.active = "plane" if self.plane is None else "features"
            return
        if self.active == "plane2" and sub and is_plane(obj, sub) and self.plane is not None:
            face = own_face(self.body, obj, sub)
            self.plane2 = None if self.plane2 == face else face
            return
        if self.active == "faces" and sub.startswith("Face"):
            key = (obj, sub)
            if key in self.faces:
                self.faces.remove(key)      # a second pick takes it out, as in SolidWorks
            else:
                self.faces.append(key)
                self.whole = False
            return
        if self.active == "plane" and sub and is_plane(obj, sub):
            self.plane = own_face(self.body, obj, sub)
            self.active = "features"
            return
        if self.plane is not None and sub and is_plane(obj, sub) and self.plane == own_face(self.body, obj, sub):
            self.plane = None
            self.active = "plane"
            return
        feature = picked_feature(self.body, obj, sub, self.mirror)
        if feature is None:
            return
        if feature in self.features:
            self.features.remove(feature)       # a second pick takes it out, as in SolidWorks
        else:
            self.features.append(feature)
            self.whole = False
        self.active = "features"

    def remove_item(self, key, row):
        """Delete in a box: the item at row goes (SolidWorks)."""
        if key == "plane":
            self.plane = None
            self.active = "plane"
        elif key == "plane2":
            self.plane2 = None
        elif key == "features" and 0 <= row < len(self.features):
            self.features.pop(row)
        elif key == "features" and 0 <= row - len(self.features) < len(self._ref_seeds()):
            self._ref_seeds().pop(row - len(self.features))
        elif key == "faces" and 0 <= row < len(self.faces):
            self.faces.pop(row)
        elif key == "bodies":
            if self.whole and row == 0:
                self.whole = False
            else:
                k = row - (1 if self.whole else 0)
                if 0 <= k < len(self.solids):
                    self.solids.pop(k)
                elif 0 <= k - len(self.solids) < len(self.free):
                    self.free.pop(k - len(self.solids))
        self.update()

    def clear_items(self, key):
        """Clear Selections in a box."""
        if key == "plane":
            self.plane = None
            self.active = "plane"
        elif key == "plane2":
            self.plane2 = None
        elif key == "features":
            self.features = []
            self.ref_seeds = []
        elif key == "faces":
            self.faces = []
        elif key == "bodies":
            self.whole = False
            self.solids = []
            self.free = []
        self.update()

    # --- the mirror
    def needs_own(self):
        """FreeWorks' own Mirror feature: faces, a secondary plane, or Geometry pattern off
        with features FreeCAD would only copy."""
        if self.faces or self.solids or self.plane2 is not None:
            return True
        if not self.features and not self._whole_pd():
            return True             # reference geometry only: FreeCAD's Mirrored needs a feature
        from . import patterns
        if any(patterns._own_ends(f) for f in patterns.with_own_ends(originals(self.features))):
            return True             # FreeCAD would copy the hole without the ends of its positions
        if any(patterns.stock_misses(f) for f in self.features):
            return True             # nor a pattern, a mirror or a Selected Contours / From Offset seed
        if any(patterns.is_dressup(f) for f in patterns.with_own_ends(originals(self.features))):
            return True             # a fillet in the list: beside another feature FreeCAD's copy lacks a piece of it
        if not self.geometry.isChecked():
            return any(str(getattr(f, "Type", "")) in UP_TO_KINDS for f in self.features)
        return False

    def wanted_type(self):
        from . import patterns
        edited = getattr(self, "edited", None)
        if edited is not None and getattr(edited, "SWStyleKind", "") == patterns.MIRROR.internal:
            return patterns.MIRROR.type     # FreeCAD closes the page of a feature swapped while it is in edit
        return patterns.MIRROR.type if self.needs_own() else "PartDesign::Mirrored"

    # --- Feature Scope (multibody parts, SolidWorks): the bodies the mirrored features change
    def _scope_page(self):
        try:
            solids = list(self.body.Tip.Shape.Solids) if self.body.Tip is not None else []
        except Exception:
            solids = []
        if len(solids) < 2:
            return None             # SolidWorks shows Feature Scope in a multibody part only
        page = QtWidgets.QWidget()
        page.setWindowTitle("Feature Scope")
        page.setObjectName("SWMirrorFeatureScope")
        lay = QtWidgets.QVBoxLayout(page)
        m = lay.contentsMargins()
        lay.setContentsMargins(m.left() + 30, m.top(), m.right(), m.bottom())
        self.scope_all = QtWidgets.QRadioButton("All bodies", page)
        self.scope_all.setObjectName("SWMirrorScopeAll")
        self.scope_some = QtWidgets.QRadioButton("Selected bodies", page)
        self.scope_some.setObjectName("SWMirrorScopeSelected")
        self.scope_auto = QtWidgets.QCheckBox("Auto-select", page)
        self.scope_auto.setObjectName("SWMirrorScopeAuto")
        self.scope_auto.setChecked(True)
        self.scope_list = QtWidgets.QListWidget(page)
        self.scope_list.setObjectName("SWMirrorScopeBodies")
        self.scope_list.setFixedHeight(80)
        self.scope_list.setToolTip("The bodies the mirrored features change: tick them")
        for w in (self.scope_all, self.scope_some, self.scope_auto, self.scope_list):
            lay.addWidget(w)
        self.scope_all.setChecked(True)
        self._scope_fill(solids, [])
        self._scope_loaded = False
        self.scope_all.toggled.connect(lambda on: self.update())
        self.scope_auto.toggled.connect(lambda on: self.update())
        self.scope_list.itemChanged.connect(lambda item: self.update())
        return page

    def _scope_fill(self, solids, picked):
        self.scope_solids = list(solids)
        self.scope_list.blockSignals(True)
        self.scope_list.clear()
        for i, solid in enumerate(solids):
            item = QtWidgets.QListWidgetItem("Body %d (%.0f mm\u00b3)" % (i + 1, solid.Volume))
            item.setFlags(item.flags() | QtCore.Qt.ItemIsUserCheckable)
            item.setCheckState(QtCore.Qt.Checked if any(solid.isSame(p) for p in picked) else QtCore.Qt.Unchecked)
            self.scope_list.addItem(item)
        self.scope_list.blockSignals(False)

    def _scope_shown(self):
        if self.scope_page is None:
            return
        self.scope_auto.setVisible(self.scope_some.isChecked())
        self.scope_list.setVisible(self.scope_some.isChecked() and not self.scope_auto.isChecked())

    def _apply_scope(self, m):
        if self.scope_page is None or m is None or m.TypeId != "PartDesign::Mirrored" and not hasattr(m, "Features"):
            return
        try:
            from . import multibody
            if getattr(self, "edited", None) is m and not self._scope_loaded:
                self._scope_loaded = True
                everything, auto, picked = multibody.scope_of(m)
                for w in (self.scope_all, self.scope_some, self.scope_auto):
                    w.blockSignals(True)
                (self.scope_all if everything else self.scope_some).setChecked(True)
                self.scope_auto.setChecked(auto)
                for w in (self.scope_all, self.scope_some, self.scope_auto):
                    w.blockSignals(False)
                self._scope_fill(multibody._base_solids(m), picked)
            everything = self.scope_all.isChecked()
            if everything and multibody.helper_of(m) is None:
                return
            picked = [self.scope_solids[i] for i in range(self.scope_list.count())
                      if self.scope_list.item(i).checkState() == QtCore.Qt.Checked and i < len(self.scope_solids)]
            multibody.set_scope(m, everything, self.scope_auto.isChecked(), picked)
        except Exception as _fw_err:
            _fw_log("mirrorpm.py:scope", _fw_err)

    def _drop_scope(self):
        """The Feature Scope step goes with the mirror it belongs to."""
        try:
            from . import multibody
            helper = multibody.helper_of(self.mirror) if self.mirror is not None else None
            if helper is not None:
                if self.body.Tip is helper:
                    self.body.Tip = self.mirror
                self.body.removeObject(helper)
                self.doc.removeObject(helper.Name)
        except Exception as _fw_err:
            _fw_log("mirrorpm.py:drop scope", _fw_err)

    def _native_pattern_selection(self):
        from swfiles.native_pattern_mirror import is_pattern_mirror
        if (not self.features
                or self.whole or self.free or self.solids or self.faces or self.plane2
                or not self.plane or self.plane[1] or self._ref_seeds()):
            return False
        edited = getattr(self, "edited", None)
        if edited is not None and not is_pattern_mirror(edited):
            return False
        pattern = self.before if self.mirror is not None else self.body.Tip
        if pattern not in self.features or pattern.TypeId != "PartDesign::LinearPattern":
            return False
        seeds = list(pattern.Originals)
        if len(seeds) != 1 or self.features not in ([pattern], [pattern, seeds[0]], [seeds[0], pattern]):
            return False
        pocket = seeds[0]
        if pocket.TypeId != "PartDesign::Pocket" or pattern.BaseFeature != pocket:
            return False
        plane = self.plane[0]
        from swfiles.native_obround_pocket_profile import eligible_pattern_mirror, mirror_axis
        axis = mirror_axis(self.body, plane)
        if axis and eligible_pattern_mirror(self.body, pattern, plane, self.mirror):
            if axis == "x":
                return self.features == [pattern] and not self.geometry.isChecked()
            return not self.geometry.isChecked() or self.features == [pattern]
        if self.geometry.isChecked() or self.features[0] != pattern:
            return False
        if not self.doc.Meta.get("FreeWorksNativePatternMirror"):
            from swfiles.native_pattern_mirror_author import eligible_for_panel
            return eligible_for_panel(self.doc, self.body, pattern, plane, self.mirror)
        support = pocket.Profile[0].AttachmentSupport
        return (plane in self.body.Group and plane.TypeId == "PartDesign::Plane"
                and bool(support) and support[0][0] == plane)

    def _begin_mirror(self, title):
        if not self.opened:
            previous = App.getActiveTransaction()
            self.doc.openTransaction(title)
            self.opened = True
            step = App.getActiveTransaction()
            if step and step != previous and step[0] == title:
                self._own_step = step

    def _make(self, native_pattern=False):
        from . import patterns
        from swfiles.native_pattern_mirror import create, is_pattern_mirror
        wanted = "PartDesign::FeaturePython" if native_pattern else self.wanted_type()
        if self.mirror is not None and (self.mirror.TypeId != wanted or is_pattern_mirror(self.mirror) != native_pattern):
            self._drop_scope()
            if getattr(self, "edited", None) is self.mirror:
                self.mirror = self.edited = patterns.replace_feature(self.body, self.mirror, wanted, patterns.MIRROR, "Mirror")
            else:
                self._drop()
        if self.mirror is None:
            self._begin_mirror(TITLE)
            self.before = self.body.Tip
            if native_pattern:
                from . import naming
                self.mirror = create(self.body, self.features, self.plane[0], naming.next_label(self.doc, "Mirror"),
                                     geometry=self.geometry.isChecked())
            else:
                self.mirror = self.body.newObject(wanted, "Mirror")
            if wanted == patterns.MIRROR.type and not native_pattern:
                sf.Feature(self.mirror, patterns.MIRROR)
                if self.mirror.Label == "Mirror":
                    try:
                        from . import naming
                        self.mirror.Label = naming.next_label(self.doc, "Mirror")      # Mirror1, as in SolidWorks
                    except Exception as _fw_err:
                        _fw_log("mirrorpm.py:635", _fw_err)
                if self.mirror.ViewObject is not None:
                    sf.View(self.mirror.ViewObject)
            if self.body.Tip is not self.mirror:
                self.body.Tip = self.mirror
            try:        # it has no shape before the rebuild, which draws the view meanwhile: the part stays (_preview)
                self.mirror.ViewObject.Visibility = self.before is None
                if self.before is not None:
                    self.before.ViewObject.Visibility = True
            except Exception as _fw_err:
                _fw_log("mirrorpm.py:645", _fw_err)
        return self.mirror

    def copies(self):
        """The shapes the mirror adds or takes away, in place (the ghost, the colour)."""
        from . import patterns
        out = []
        if self.plane is None:
            return out
        try:
            point, normal = patterns.mirror_plane(*self.plane, body=self.body)
            from swfiles.native_pattern_mirror import is_pattern_mirror, removed_material
            if is_pattern_mirror(self.mirror):
                return [removed_material(self.mirror.BaseFeature).mirror(point, normal)]
            planes2 = [patterns.mirror_plane(*self.plane2, body=self.body)] if self.plane2 is not None else []
            tools = []
            for f in self.features:
                tools.extend(shape for shape, _cut in patterns.tools_of(f))
            if self.faces:
                tools.extend(patterns.faces_solids([o.Shape.getElement(s) for o, s in self.faces],
                                                   patterns.keeps_faces(self.mirror, self.faces),
                                                   self.faces[0][0].Shape))
            if self.whole and self.before is not None:
                tools.append(self.before.Shape)
            if self.solids:
                part = self._part_shape().Solids
                for i in sorted({self._solid_of(o, s) for o, s in self.solids} - {None}):
                    tools.append(part[i])
            for shape in tools:
                first = shape.mirror(point, normal)
                out.append(first)
                for p2, n2 in planes2:
                    out.append(shape.mirror(p2, n2))
                    if not self.seed_only.isChecked():
                        out.append(first.mirror(p2, n2))
        except Exception as _fw_err:
            _fw_log("mirrorpm.py:678", _fw_err)
        return out

    def _drop(self):
        if self.mirror is not None:
            self._drop_scope()
            name = self.mirror.Name
            self.body.removeObject(self.mirror)
            self.doc.removeObject(name)
            self.mirror = None
            if self.before is not None and self.before in self.body.Group:
                self.body.Tip = self.before
                try:
                    self.before.ViewObject.Visibility = True
                except Exception as _fw_err:
                    _fw_log("mirrorpm.py:692", _fw_err)

    def _whole_pd(self):
        """The active body mirrored by the PartDesign Mirror (fused into it): Merge solids on."""
        return self.whole and self.merge.isChecked()

    def _free_sources(self):
        return list(self.free) + ([self.body] if self.whole and not self.merge.isChecked() else [])

    def _knits(self):
        """Knit surfaces: one Surface-Knit per surface body and its copy."""
        from . import surfacepms
        want = []
        if self.knit.isChecked():
            for m in self.free_made:
                try:
                    if m.Source is not None and not m.Source.Shape.Solids and m.Source.Shape.Faces:
                        want.append(m)
                except Exception as _fw_err:
                    _fw_log("mirrorpm.py:711", _fw_err)
        for k in self.knit_made[len(want):]:
            try:
                self.doc.removeObject(k.Name)
            except Exception as _fw_err:
                _fw_log("mirrorpm.py:716", _fw_err)
        self.knit_made = self.knit_made[:len(want)]
        for i, m in enumerate(want):
            if i < len(self.knit_made):
                k = self.knit_made[i]
            else:
                k = surfacepms.make(self.doc, "SurfaceKnit")
                self.knit_made.append(k)
            k.Surfaces = [(m.Source, ""), (m, "")]
        if self.knit_made:
            self.doc.recompute()
        ok = True
        for k in self.knit_made:
            if "Invalid" in k.State or k.Shape.isNull():
                ok = False
            try:
                for o in k.Surfaces:
                    o[0].ViewObject.Visibility = False
                if self.propagate.isChecked():
                    k.ViewObject.ShapeAppearance = k.Surfaces[0][0].ViewObject.ShapeAppearance
            except Exception as _fw_err:
                _fw_log("mirrorpm.py:737", _fw_err)
        return ok

    def _free_mirrors(self):
        """Part::Mirroring copies of the free Bodies to Mirror about the plane; True when all are
        valid."""
        from . import patterns
        try:
            from . import naming
        except Exception:
            naming = None
        sources = self._free_sources()
        for m in self.free_made[len(sources):]:
            try:
                self.doc.removeObject(m.Name)
            except Exception as _fw_err:
                _fw_log("mirrorpm.py:753", _fw_err)
        self.free_made = self.free_made[:len(sources)]
        if not self.opened and sources:
            self._begin_mirror(TITLE)
        point, normal = patterns.mirror_plane(*self.plane)
        if self.plane[1]:       # a face is given in its body's coordinates, the bodies here stand in the document's
            from . import ownframe
            place = ownframe.holder(self.plane[0])
            point, normal = place.multVec(point), place.Rotation.multVec(normal)
        ok = True
        for k, src in enumerate(sources):
            if k < len(self.free_made):
                m = self.free_made[k]
            else:
                m = self.doc.addObject("Part::Mirroring", "Mirror")
                if naming is not None:
                    try:
                        m.Label = naming.next_label(self.doc, TITLE)
                    except Exception as _fw_err:
                        _fw_log("mirrorpm.py:769", _fw_err)
                self.free_made.append(m)
            m.Source = src
            m.Base = point
            m.Normal = normal
        if self.free_made:
            self.doc.recompute()
            from . import wecopies
            wecopies.made(self.doc)
        for m in self.free_made:
            if "Invalid" in m.State or m.Shape.isNull():
                ok = False
            try:
                if self.propagate.isChecked():
                    m.ViewObject.ShapeAppearance = m.Source.ViewObject.ShapeAppearance
            except Exception as _fw_err:
                _fw_log("mirrorpm.py:783", _fw_err)
        return self._knits() and ok

    def _drop_free(self):
        for k in self.knit_made:
            try:
                self.doc.removeObject(k.Name)
            except Exception as _fw_err:
                _fw_log("mirrorpm.py:791", _fw_err)
        self.knit_made = []
        for m in self.free_made:
            try:
                self.doc.removeObject(m.Name)
            except Exception as _fw_err:
                _fw_log("mirrorpm.py:797", _fw_err)
        if self.free_made:
            from . import wecopies
            wecopies.made(self.doc)
        self.free_made = []

    def _ref_seeds(self):
        if self.ref_seeds is None:
            from . import refpattern
            m = getattr(self, "edited", None) or self.mirror
            self.ref_seeds = list(getattr(m, refpattern.SEEDS, None) or []) if m is not None else []
        return self.ref_seeds

    def update(self):
        edited = getattr(self, "edited", None)
        if edited is not None and not getattr(self, "_preview_restored", False):
            from . import patterns
            self._preview_restored = True
            if patterns._stamp(edited) in _FULL_PREVIEWS:
                with QtCore.QSignalBlocker(self.partial):
                    self.full.setChecked(True)
        missing = self.missing()
        from swfiles.native_pattern_mirror import is_pattern_mirror
        native_pattern = self._native_pattern_selection()
        if is_pattern_mirror(getattr(self, "edited", None)) and not native_pattern:
            self.ok = False
            self.message.setText(missing or "Select the original datum plane and the linear pattern, optionally followed by its Pocket.")
            self.message.setStyleSheet(_error_css())
            self._plane_guides()
            self._preview()
            self._show()
            return
        if missing:
            self._drop_free()
            self._drop()
            self.doc.recompute()
            no_prompt(self.message, missing)     # pkg124: SolidWorks shows no prompt in the page, the blue box waits
            try:
                Gui.getMainWindow().statusBar().showMessage(missing, 0)
            except Exception as _fw_err:
                _fw_log("mirrorpm.py:817", _fw_err)
            self.ok = False
        elif not (self.features or self._whole_pd() or self.faces or self.solids or self._ref_seeds()):
            # only bodies outside the active body: no PartDesign mirror, one copy of each
            self._drop()
            try:
                good = self._free_mirrors()
                text = "" if good else "The mirror could not be made."
            except Exception as error:
                good, text = False, str(error)
            self.message.setText(text)
            self.message.setStyleSheet("" if good else "color: #c00000;")
            self.ok = good
        else:
            if self._free_sources():
                self._free_mirrors()
            else:
                self._drop_free()
            m = self._make(native_pattern)
            from . import patterns
            try:
                obj, sub = self.plane
                if native_pattern:
                    m.Originals = list(self.features)
                    m.MirrorPlane = (obj, [sub])
                    m.GeometryPattern = self.geometry.isChecked()
                elif m.TypeId == "PartDesign::Mirrored":
                    if self._whole_pd():
                        m.Originals = []
                        m.TransformMode = "Whole shape"
                    else:
                        m.TransformMode = "Features"
                        m.Originals = originals(self.features)
                    m.MirrorPlane = (obj, [sub])
                    patterns.keep_options(m, self.geometry.isChecked(), self.propagate.isChecked())
                else:
                    m.Plane = [(obj, [sub])]
                    m.Plane2 = [(self.plane2[0], [self.plane2[1]])] if self.plane2 is not None else []
                    if hasattr(m, "SeedOnly"):
                        m.SeedOnly = self.seed_only.isChecked() and self.plane2 is not None
                    patterns.take_features(m, originals(self.features))
                    patterns.take_faces(m, self.faces)
                    m.Whole = self._whole_pd()
                    if "Bodies" in m.PropertiesList:
                        m.Bodies = [(o, [s]) for o, s in self.solids]
                    if "MergeSolids" in m.PropertiesList:
                        m.MergeSolids = self.merge.isChecked()
                    m.GeometryPattern = self.geometry.isChecked()
                    m.Propagate = self.propagate.isChecked()
                from . import refpattern
                if self._ref_seeds() or refpattern.SEEDS in m.PropertiesList:
                    refpattern.set_seeds(m, self._ref_seeds())
                self.doc.recompute()
                if refpattern.SEEDS in m.PropertiesList:
                    refpattern.sync(m)
                bad = "Invalid" in m.State or not m.isValid()
                text = m.getStatusString() if bad else ""
            except Exception as error:
                bad, text = True, str(error)
            if bad:
                self.message.setText(text or "The mirror could not be made.")
                self.message.setStyleSheet(_error_css())
                self.ok = False
            else:
                from . import lostpicks
                self.message.setText(lostpicks.alone_note(m))
                self.message.setStyleSheet("")
                self.ok = True
                self._colour(m)
                self._apply_scope(m)
        self._plane_guides()
        self._preview()
        self._show()

    def _plane_bounds(self, plane):
        """Fit an origin plane to the seed in its own coordinates, even on a moved body."""
        from . import planes
        if self.before is None or planes.is_datum(plane) or planes.manual_box(plane):
            return None
        box = self.before.Shape.BoundBox
        if not box.isValid():
            return None
        world = plane.getGlobalPlacement()
        frame = world.inverse().multiply(self.body.getGlobalPlacement())
        corners = [frame.multVec(App.Vector(x, y, z)) for x in (box.XMin, box.XMax)
                   for y in (box.YMin, box.YMax) for z in (box.ZMin, box.ZMax)]
        def span(values):
            low, high = min(values), max(values)
            pad = max(0.05 * (high - low), 0.5)
            return low - pad, high + pad
        u = world.Rotation.multVec(App.Vector(1, 0, 0))
        v = world.Rotation.multVec(App.Vector(0, 1, 0))
        return (world.Base, u, v) + span([p.x for p in corners]) + span([p.y for p in corners])

    def _plane_guides(self):
        # Selection is cleared after each pick. Keep the chosen planes visible
        # in the unpickable overlay until the page closes or the pick is removed.
        if self.ghost.root is None:
            return
        try:
            from . import planes, treehover
            guides = self.ghost.guides
            guides.removeAllChildren()
            picked = []
            for pair in (self.plane, self.plane2):
                if pair and not pair[1] and is_datum_plane(pair[0]) and pair[0] not in picked:
                    picked.append(pair[0])
            if not picked or not planes.enabled():
                return
            for plane in picked:
                if treehover.drawn() == (plane.Document.Name, plane.Name):
                    treehover.clear()
            fitted = {p.Name: self._plane_bounds(p) for p in picked}
            shape = planes._read(planes.inventor(picked, fitted=fitted))
            depth = coin.SoDepthBuffer()
            depth.function.setValue(coin.SoDepthBuffer.ALWAYS)
            depth.write = False
            guides.addChild(depth)
            guides.addChild(shape)
        except Exception as error:
            _fw_log("mirrorpm.py:plane guide", error)

    def _cut_rims(self, mirror, partial):
        """Outline the finished pocket walls, never the untrimmed Through All tool."""
        if self.ghost.root is None:
            return False
        try:
            import Part
            from . import filletpm
            seed = self.before
            tool = seed.AddSubShape
            if (tool.isNull() or tool.countElement("Face") != 3 or
                    not any(isinstance(f.Surface, Part.Cylinder) for f in tool.Faces)):
                return False
            # Toggling Full/Partial changes only the overlays. Reuse at most
            # one pair for this panel, invalidated by any changed input or frame.
            shapes = (seed.BaseFeature.Shape, seed.Shape, mirror.Shape, tool)
            from . import asmincontext
            place = asmincontext.body_frame(self.body)
            view_key = (tuple(place.Base), place.Rotation.Q, Gui.getMainWindow().devicePixelRatioF())
            saved = getattr(self, "_cut_cache", None)
            if (saved is None or saved[0] != view_key or
                    not all(a.isSame(b) and a.Orientation == b.Orientation for a, b in zip(shapes, saved[1]))):
                self._cut_cache = (view_key, shapes, {})
            nodes = self._cut_cache[2]
            if partial in nodes:
                outline, source = nodes[partial]
                self.ghost.show([])
                self.ghost.body.addChild(outline)
                if source is not None:
                    self.ghost.source.addChild(source)
                return True
            pairs = [(shapes[1], shapes[2])]
            if not partial:
                pairs.append((shapes[0], shapes[1]))
            points, lengths = [], []
            from . import asmincontext
            frame = asmincontext.body_frame(self.body).toMatrix()
            for base, result in pairs:
                if max(base.countElement("Face"), result.countElement("Face")) > 512:
                    return False
                walls = [face for face in filletpm.new_faces(base, result)
                         if isinstance(face.Surface, Part.Cylinder)]
                if not walls:
                    return False
                for wall in walls:
                    rims = [e for e in wall.Edges if e.isClosed() and isinstance(e.Curve, Part.Circle)]
                    if len(rims) != 2 or len(lengths) >= 64:
                        return False
                    for rim in rims:
                        loop = rim.discretize(Number=65)
                        points.extend(tuple(frame.multVec(v)) for v in loop)
                        lengths.append(len(loop))
            node = coin.SoSeparator()
            node.setName("FWMirrorCutRims")
            color = coin.SoBaseColor()
            color.rgb.setValue(1.0, 0.91, 0.08)
            style = coin.SoDrawStyle()
            style.lineWidth = 1.5 * Gui.getMainWindow().devicePixelRatioF()
            depth = coin.SoDepthBuffer()
            depth.function.setValue(coin.SoDepthBuffer.ALWAYS)
            depth.write = False
            coords = coin.SoCoordinate3()
            coords.point.setValues(0, len(points), points)
            lines = coin.SoLineSet()
            lines.numVertices.setValues(0, len(lengths), lengths)
            for child in (color, style, depth, coords, lines):
                node.addChild(child)
            self.ghost.show([])
            self.ghost.body.addChild(node)
            source = None
            if partial:
                try:
                    pair = _pocket_wall(seed, mirror)
                    if pair:
                        source = _wall_node(self.body, pair, (0.0, 0.68, 1.0))
                        if source is not None:
                            self.ghost.source.addChild(source)
                except Exception as error:
                    _fw_log("mirrorpm.py:source wall", error)
                    return True
            nodes[partial] = (node, source)
            return True
        except Exception as error:
            _fw_log("mirrorpm.py:cut preview", error)
            return False

    def _preview(self):
        """Partial preview: the part as it was with the copies as a ghost; Full: the result."""
        m = self.mirror
        partial = self.partial.isChecked()
        try:
            if m is None or not self.ok:
                self.ghost.show([])
                return
            if (self.before is not None and self.before.TypeId == "PartDesign::Pocket"
                    and self.features == [self.before] and not self.faces and not self.whole
                    and not self.solids and not self.free):
                if self._cut_rims(m, partial):
                    m.ViewObject.Visibility = False
                    self.before.ViewObject.Visibility = True
                    return
                # For other single pockets, show the real result in either mode.
                partial = False
            if partial:
                copies = self.copies()
                from . import asmincontext
                frame = asmincontext.body_frame(self.body)
                if not frame.isIdentity():
                    for copy in copies:
                        copy.Placement = frame.multiply(copy.Placement)
                self.ghost.show(copies)
                m.ViewObject.Visibility = False
                if self.before is not None:
                    self.before.ViewObject.Visibility = True
            else:
                self.ghost.show([])
                m.ViewObject.Visibility = True
                if self.before is not None:
                    self.before.ViewObject.Visibility = False
        except Exception as _fw_err:
            _fw_log("mirrorpm.py:901", _fw_err)
        finally:
            from . import patternpreview
            patternpreview.on_page(m)

    def _colour(self, m):
        """Propagate visual properties: the copies take the originals' colour."""
        try:
            vobj = m.ViewObject
            if vobj is None:
                return
            base_app = vobj.ShapeAppearance[0]
            sources = list(self.features) + [o for o, _ in self.faces]
            if not self.propagate.isChecked() or not sources:
                vobj.ShapeAppearance = [base_app]
                return
            colour = None
            for src in sources:
                try:
                    app = src.ViewObject.ShapeAppearance[0]
                except Exception:
                    continue
                if tuple(app.DiffuseColor) != tuple(base_app.DiffuseColor):
                    colour = app
                    break
            if colour is None:
                vobj.ShapeAppearance = [base_app]
                return
            boxes = []
            for shape in self.copies():
                box = shape.BoundBox
                box.enlarge(1e-3)
                boxes.append(box)
            apps = []
            for face in m.Shape.Faces:
                c = face.CenterOfMass
                apps.append(colour if any(b.isInside(c) for b in boxes) else base_app)
            vobj.ShapeAppearance = apps
        except Exception as _fw_err:
            _fw_log("mirrorpm.py:937", _fw_err)

    def _solid_names(self):
        """The picked bodies as the Solid Bodies folder names them."""
        try:
            from . import multibody
            names = [n.replace("\u200b", "") for n, _s in multibody.solids(self.body)]
        except Exception:
            names = []
        out = []
        for o, s in self.solids:
            i = self._solid_of(o, s)
            out.append(names[i] if i is not None and i < len(names) else "%s@%s" % (s, o.Label))
        return out

    def _show(self):
        self.message.setVisible(bool(self.message.text()))
        self._scope_shown()
        def name(pick):
            if pick is None:
                return []
            obj, sub = pick
            return ["%s@%s" % (sub, obj.Label) if sub else obj.Label]
        self.boxes["plane"].fill(name(self.plane), self.active == "plane")
        self.boxes["plane2"].fill(name(self.plane2), self.active == "plane2")
        self.seed_only.setEnabled(self.plane2 is not None)
        self.seed_only.setToolTip("Mirror only the original features about the secondary plane, not the first copy"
                                  if self.plane2 is not None else "Select a secondary mirror plane first.")
        self.boxes["features"].fill([f.Label for f in self.features] + [f.Label for f in self._ref_seeds()],
                                    self.active == "features")
        self.boxes["faces"].fill([n for pick in self.faces for n in name(pick)], self.active == "faces")
        self.boxes["bodies"].fill(([self.body.Label] if self.whole else []) + self._solid_names() +
                                  [o.Label for o in self.free], self.active == "bodies")
        has_bodies = bool(self.whole or self.solids or self.free)
        self.merge.setVisible(has_bodies)
        self.knit.setVisible(has_bodies)
        self.knit.setEnabled(any(not o.Shape.Solids for o in self.free if hasattr(o, "Shape")))
        if has_bodies:
            self._open_bodies()
        # Secondary Mirror Face/Plane and Faces to Mirror start folded, as SolidWorks (1366x768 look
        # check, features-416); one holding a pick opens, so an edited mirror shows what it uses
        if self.plane2 is not None:
            self._open_bodies(key="plane2")
        if self.faces:
            self._open_bodies(key="faces")

    def _open_bodies(self, tries=6, key="bodies"):
        """Bodies to Mirror starts folded (SolidWorks); a body in it opens the group, as SolidWorks
        shows a picked surface body in its box (PM thread, pmrp8)."""
        try:
            from . import pmlayout
            box = self.boxes[key]
            if box.list.isVisible():
                return
            group = box
            while group is not None and not group.inherits("QSint::ActionGroup"):
                group = group.parentWidget()
            if group is not None and not pmlayout._group_open(group):
                pmlayout._show_hide(group)
        except Exception as _fw_err:
            _fw_log("mirrorpm.py:998", _fw_err)
            return
        if tries > 0:
            QtCore.QTimer.singleShot(250, lambda: _alive_panel(self) and self._open_bodies(tries - 1, key))

    # --- check and cross
    def getStandardButtons(self):
        return QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel

    def _page_destroyed(self, *args):
        # A direct closeDialog bypasses both accept and reject. Wait for
        # Qt to finish deleting the page before touching the document.
        if not getattr(self, "_finished", False):
            QtCore.QTimer.singleShot(0, self._abandoned)

    def _abandoned(self):
        if getattr(self, "_finished", False):
            return
        self._finished = True
        try:
            step = getattr(self, "_own_step", None)
            if (step and current() in (None, self) and self.doc in App.listDocuments().values()
                    and self.doc.HasPendingTransaction and step == App.getActiveTransaction()):
                self._rollback()
        except Exception as error:
            _fw_log("mirrorpm.py:abandoned mirror", error)
        finally:
            self._close(external=True)

    def _close(self, external=False):
        global _current
        self._finished = True
        if external:
            self.ok = self.opened = False
        if _current is self:
            _current = None
        self._cut_cache = None
        self.ghost.remove()
        from . import patternpreview
        patternpreview.on_page(None)
        for w in self._views:
            try:
                w.removeEventFilter(self._esc)
            except Exception as _fw_err:
                _fw_log("mirrorpm.py:1004", _fw_err)
        self._views = []
        try:
            Gui.Selection.removeObserver(self)
        except Exception as _fw_err:
            _fw_log("mirrorpm.py:1009", _fw_err)
        if not external:
            Gui.Control.closeDialog()

    def missing(self):
        return check(self.plane, list(self.features) + list(self.free) + list(self._ref_seeds()), self.whole,
                     self.faces, self.solids)

    def accept(self):
        if not self.ok:
            missing = self.missing()
            if missing:             # OK does nothing: say why on the page
                say(self.message, missing)
            return False
        try:
            for m in self.free_made:
                m.ViewObject.Visibility = not any(m in [o for o, _s in k.Surfaces] for k in self.knit_made)
            for k in self.knit_made:
                k.ViewObject.Visibility = True
        except Exception as _fw_err:
            _fw_log("mirrorpm.py:1021", _fw_err)
        if self.mirror is None:
            self.doc.commitTransaction()
            self._close()
            return True
        try:
            self.mirror.ViewObject.Visibility = True
            if self.before is not None:
                self.before.ViewObject.Visibility = False
            from . import multibody
            helper = multibody.helper_of(self.mirror)
            if helper is not None and self.body.Tip is helper:      # Feature Scope: its step shows the part
                self.mirror.ViewObject.Visibility = False
                helper.ViewObject.Visibility = True
            from swfiles.native_pattern_mirror import is_pattern_mirror
            if is_pattern_mirror(getattr(self, "edited", None)) and self.body.Tip != self.mirror:
                self.mirror.ViewObject.Visibility = False
                self.body.Tip.ViewObject.Visibility = True
            tip = self.body.Tip
            if (getattr(self, "edited", None) == self.mirror and tip is not None and tip != self.mirror
                    and tip.isDerivedFrom("PartDesign::Feature")):
                # Edit Feature on an earlier step: the page showed that step, OK goes back to the finished part.
                self.mirror.ViewObject.Visibility = False
                tip.ViewObject.Visibility = True
        except Exception as _fw_err:
            _fw_log("mirrorpm.py:1031", _fw_err)
        from . import lostpicks
        lostpicks.settle(self.mirror)
        self.doc.commitTransaction()
        _remember_preview(self.mirror, self.full.isChecked())
        self._close()
        return True

    def reject(self):
        self._rollback()
        self._close()
        return True

    def _rollback(self):
        from . import patternpm
        names = patternpm._names(self.mirror, getattr(self, "edited", None))
        if self.opened:
            from . import asmincontext
            asmincontext.cancel(self.doc)
        for name in names:          # made by the Mirror spec command: Cancel leaves nothing
            sf.drop_made(self.doc, name)
        solidbody.show_again(self.solid)
        self.free_made = [m for m in self.free_made if _alive(m) and self.doc.getObject(m.Name) is not None]
        self._drop_free()
        self.doc.recompute()
        try:
            self.body.Tip.ViewObject.Visibility = True
        except Exception as _fw_err:
            _fw_log("mirrorpm.py:1045", _fw_err)


def _alive_panel(panel):
    try:
        return panel.boxes["bodies"].list.objectName() != ""
    except Exception:
        return False


def _alive(obj):
    try:
        obj.Name
        return True
    except Exception:
        return False


class MirrorCommand:
    def GetResources(self):
        return {"Pixmap": "PartDesign_Mirrored", "MenuText": TITLE,
                "ToolTip": "Copies features or the body across a plane or flat face"}

    def IsActive(self):
        return App.ActiveDocument is not None and not Gui.Control.activeDialog()

    def Activated(self):
        from . import asmincontext
        doc = asmincontext.begin(App.ActiveDocument)
        body = refplane.body_of(doc)
        if body is None:
            solid = solidbody.whole_part(doc)
            if solid is not None:
                QtCore.QTimer.singleShot(0, lambda: solidbody.open_page(doc, solid, MirrorPanel, TITLE))
                return
            # SolidWorks 2025: a weldment / multibody part without a Part Design body mirrors its bodies
            # (structure system members included) with Bodies to Mirror
            # (structure system members included) with Bodies to Mirror; a part of surface bodies only too
            if any(o.TypeId != "PartDesign::Body" and free_body(o, None) for o in doc.Objects):
                picks = preselected(doc)
                QtCore.QTimer.singleShot(0, lambda: Gui.Control.showDialog(BodiesMirrorPanel(doc, picks)))
                return
            Gui.runCommand("PartDesign_Mirrored", 0)
            return
        picks = preselected(doc)
        QtCore.QTimer.singleShot(0, lambda: Gui.Control.showDialog(MirrorPanel(doc, body, picks)))


def plane_of(obj, sub):
    """(base, normal) of a flat face or a plane object, or None."""
    if not sub and obj.TypeId in ("App::Plane", "PartDesign::Plane", "Part::DatumPlane"):
        place = obj.getGlobalPlacement()        # its face has no end, and so no middle either
        return App.Vector(place.Base), place.Rotation.multVec(App.Vector(0, 0, 1))
    try:
        shape = obj.getSubObject(sub) if sub else None
    except Exception:
        shape = None
    if shape is None or shape.isNull():
        faces = getattr(getattr(obj, "Shape", None), "Faces", [])
        shape = faces[0] if len(faces) == 1 else None
    if shape is None or not hasattr(shape, "Surface") or shape.Surface.TypeId != "Part::GeomPlane":
        return None
    from . import weplace
    place = weplace.place_of(obj)               # (a face is read in the coordinates of the part it stands in)
    return place.multVec(shape.CenterOfMass), place.Rotation.multVec(shape.normalAt(0, 0))


def _follows(mirror, pick, base, normal):
    """The copy keeps a link to the picked plane or face, so that it goes along when that moves. FreeCAD reads some planes
    wrongly (a PartDesign plane as if it stood in the origin): then the copy keeps the place it has now."""
    if pick is None or "MirrorPlane" not in mirror.PropertiesList or pick[0].TypeId == "PartDesign::Plane":
        return
    obj, sub = pick
    holder = obj.getParentGeoFeatureGroup()
    ways = [(obj, sub)]
    if sub and holder is not None and holder.TypeId == "PartDesign::Body":
        ways.append((holder, "%s.%s" % (obj.Name, sub)))        # its face with the place of the body, if that was moved
    for link, name in ways:
        try:
            mirror.MirrorPlane = (link, [name])
            mirror.recompute()
            at, way = mirror.Base, mirror.Normal
            if mirror.isValid() and abs(way.dot(normal)) > (1 - 1e-9) * way.Length * normal.Length \
                    and abs((at - base).dot(normal)) < 1e-6:
                return
        except Exception as _fw_err:
            _fw_log("mirrorpm.py:follows", _fw_err)
    mirror.MirrorPlane = None
    mirror.Base, mirror.Normal = base, normal


def mirror_bodies(doc, plane, bodies, pick=None):
    """A Part Mirror per body about plane (base, normal), which is that of pick (obj, sub); a structure member's copy
    keeps a link to its source (WeldMirrorSource) so the cut list counts it with the member."""
    base, normal = plane
    made = []
    for b in bodies:
        m = doc.addObject("Part::Mirroring", "Mirror")
        part = b.getParentGeoFeatureGroup()
        at, way = base, normal
        if part is not None and part.TypeId == "App::Part":
            # FreeCAD mirrors a body in the coordinates of the part it stands in: the copy goes into that part too, and
            # along when the part is moved. (Beside it, the copy of a body in a moved part stood somewhere else.)
            part.addObject(m)
            back = part.getGlobalPlacement().inverse()
            at, way = back.multVec(base), back.Rotation.multVec(normal)
        m.Source = b
        m.Base = at
        m.Normal = way
        _follows(m, pick, at, way)
        m.Label = "Mirror-%s" % b.Label
        m.addProperty("App::PropertyLink", "WeldMirrorSource", "FreeCAD", "The body this mirrors")
        m.WeldMirrorSource = b
        m.setEditorMode("WeldMirrorSource", 2)
        made.append(m)
    doc.recompute()
    try:
        from . import wecopies, wecutlist
        wecopies.remember(doc)
        wecutlist.update(doc)
    except Exception as _fw_err:
        _fw_log("mirrorpm.py:1126", _fw_err)
    return made


class _TakeOut(QtCore.QObject):
    """The Delete key in the boxes of BodiesMirrorPanel (pmlistmenu's right-click menu uses it as well)."""

    def __init__(self, page):
        super().__init__(page.plane_list)
        self.page = page
        for box in (page.plane_list, page.body_list):
            box.installEventFilter(self)

    def eventFilter(self, box, event):
        if event.type() in (QtCore.QEvent.ShortcutOverride, QtCore.QEvent.KeyPress) and \
                event.key() in (QtCore.Qt.Key_Delete, QtCore.Qt.Key_Backspace):
            if event.type() == QtCore.QEvent.KeyPress:
                self.page.take_out(box)
            event.accept()              # else FreeCAD's own Delete takes the picked body out of the part
            return True
        return False


class BodiesMirrorPanel:
    """Mirror in a part without a Part Design body (a weldment, a multibody part): Mirror Face/Plane and
    Bodies to Mirror, as SolidWorks' Mirror PropertyManager shows them for bodies."""

    def __init__(self, doc, picks=()):
        self.doc = doc
        self.plane = None          # (obj, sub)
        self.bodies = []
        groups = []
        for title, name in (("Mirror Face/Plane", "SWMirrorBodiesPlane"), ("Bodies to Mirror", "SWMirrorBodiesList")):
            g = QtWidgets.QWidget()
            g.setWindowTitle(title)
            lay = QtWidgets.QVBoxLayout(g)
            lst = QtWidgets.QListWidget(g)
            lst.setObjectName(name)
            lst.setMaximumHeight(28 if "Plane" in name else 90)
            lay.addWidget(lst)
            groups.append(g)
        groups[0].setProperty("swstyle_pm_title", TITLE)
        groups[0].setProperty("swstyle_pm_icon", "FEATURES_MIRROR")
        self.plane_list = groups[0].findChild(QtWidgets.QListWidget)
        self.body_list = groups[1].findChild(QtWidgets.QListWidget)
        self.message = QtWidgets.QLabel(groups[0])
        self.message.setObjectName("SWMirrorBodiesMessage")
        self.message.setWordWrap(True)
        self.message.hide()
        groups[0].layout().insertWidget(0, self.message)
        self.form = groups
        self._keys = _TakeOut(self)
        for obj, sub in [(p[0], p[1]) if isinstance(p, (tuple, list)) else (p, "") for p in picks]:
            self._take(obj, sub)
        Gui.Selection.addObserver(self)
        for ms in (300, 900, 1500, 2100):   # Bodies to Mirror starts folded on a feature page; here it is the input
            QtCore.QTimer.singleShot(ms, self._unfold)

    def _unfold(self):
        try:
            from . import pmlayout
            w = self.body_list
            while w is not None and not w.inherits("QSint::ActionGroup"):
                w = w.parentWidget()
            if w is not None and not pmlayout._group_open(w):
                pmlayout._show_hide(w)
        except Exception as _fw_err:
            _fw_log("mirrorpm.py:1168", _fw_err)

    def _take(self, obj, sub):
        if obj is None:
            return
        if self.plane is None and plane_of(obj, sub) is not None:
            self.plane = (obj, sub)
            self.plane_list.clear()
            self.plane_list.addItem("%s%s" % (obj.Label, ("@" + sub) if sub else ""))
            self._said()
            return
        if obj not in self.bodies and (getattr(getattr(obj, "Shape", None), "Solids", None) or free_body(obj, None)):
            self.bodies.append(obj)
            self.body_list.addItem(obj.Label)
            self._said()

    def _missing(self):
        if self.plane is None:
            return "Select a face or plane to mirror about."
        return "" if self.bodies else "Select the bodies to mirror."

    def _said(self):
        """What OK has said stays while it is still so."""
        if not self.message.isHidden() and self.message.text() != self._missing():
            self.message.hide()

    def take_out(self, box):
        """Delete in a box: the marked pick."""
        row = box.currentRow()
        if box is self.plane_list:
            self.plane = None
            box.clear()
        elif row >= 0 and box.selectedItems():
            box.takeItem(row)
            del self.bodies[row]

    def addSelection(self, doc, name, sub, _pos):
        if doc != self.doc.Name:
            return
        self._take(self.doc.getObject(name), sub)

    def _done(self):
        try:
            Gui.Selection.removeObserver(self)
        except Exception as _fw_err:
            _fw_log("mirrorpm.py:1191", _fw_err)

    def accept(self):
        if self.plane is None or not self.bodies:
            say(self.message, self._missing())      # OK does nothing: say why on the page
            return False
        self._done()
        self.doc.openTransaction(TITLE)
        try:
            mirror_bodies(self.doc, plane_of(*self.plane), self.bodies, self.plane)
        except BaseException:
            try:
                self.doc.abortTransaction()
            except Exception:
                pass
            raise
        self.doc.commitTransaction()
        Gui.Control.closeDialog()
        return True

    def reject(self):
        self._done()
        Gui.Control.closeDialog()
        return True


def preselected(doc):
    """What was picked before the tool, in order. A feature picked in the tree and then one of its
    own edges or faces in the view stay two picks, as in SolidWorks: FreeCAD's resolved selection
    folds them into one entry (the edge only), so the complete selection is read first."""
    from . import fmtree
    row = fmtree.history_row()
    if row is not None and row.Document is doc:
        return [(row, "")]
    picks = []
    try:
        entries = [e for e in Gui.Selection.getCompleteSelection() if getattr(e, "Object", None) is not None
                   and e.Object.Document is doc]
    except Exception:
        entries = []
    if not entries:
        from . import asmincontext
        entries = Gui.Selection.getSelectionEx(doc.Name) or asmincontext.own_selection(doc)
    for entry in entries:
        for sub in (entry.SubElementNames or ("",)):
            p = refplane.resolve(entry.Object, sub)
            if p not in picks:
                picks.append(p)
    return picks


COMMAND = "SWStyle_Mirror"


def register():
    try:
        if COMMAND not in Gui.listCommands():
            Gui.addCommand(COMMAND, MirrorCommand())
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: %s not added: %s\n" % (COMMAND, error))
