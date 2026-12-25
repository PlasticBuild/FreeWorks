# SPDX-License-Identifier: LGPL-2.1-or-later
""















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
from . import naming, ownframe, pmboxes, scratchdoc
from .facemerge import tidy

TYPE = "PartDesign::FeaturePython"
COMMAND = "SWStyle_DeleteFace"
OPTIONS = ["Delete", "Delete and Patch", "Delete and Fill"]


def _same(a, b):
    return a.isSame(b)


def boundary_loops(faces):
    """Edges used by only one of the faces, grouped into connected loops."""
    import Part
    count = []
    buckets = {}
    for f in faces:
        # OrderedEdges keeps a seam twice (once each way round), so it never counts as free
        for e in (e for w in f.Wires for e in w.OrderedEdges):
            # A surface pole has no curve and cannot bound a hole.
            if e.Degenerated:
                continue
            # Hash narrows the candidates. Only isSame establishes identity.
            bucket = buckets.setdefault(e.hashCode(), [])
            for item in bucket:
                if _same(item[0], e):
                    item[1] += 1
                    break
            else:
                item = [e, 1]
                bucket.append(item)
                count.append(item)
    free = [e for e, n in count if n == 1]
    if not free:
        return []
    return Part.sortEdges(free)


def _plane_key(wire):
    try:
        plane = wire.findPlane(1e-6)
    except Exception:
        plane = None
    if plane is None:
        return None
    n = App.Vector(plane.Axis)
    n.normalize()
    if n.x < -1e-9 or (abs(n.x) < 1e-9 and (n.y < -1e-9 or (abs(n.y) < 1e-9 and n.z < 0))):
        n = n * -1
    d = n.dot(App.Vector(plane.Position))
    return n, d


def fill_faces(loops, keep=None, tangent=False):
    """One new face per hole: loops on one plane become one face with holes in it (a deleted
    top face with holes through it comes back as one face with those holes), any other loop gets
    a filling surface. With tangent, a single loop gets a surface tangent to the keep faces round
    it (a loop with holes inside it stays flat, a filling surface can't have holes)."""
    import Part
    groups, others = [], []
    for loop in loops:
        try:
            wire = Part.Wire(Part.__sortEdges__(loop))
        except Exception:
            others.append(loop)
            continue
        key = _plane_key(wire) if wire.isClosed() else None
        if key is None:
            others.append(loop)
            continue
        for g in groups:
            if (g[0][0] - key[0]).Length < 1e-7 and abs(g[0][1] - key[1]) < 1e-6:
                g[1].append(wire)
                break
        else:
            groups.append([key, [wire]])
    out = []
    for key, wires in groups:
        if tangent and keep and len(wires) == 1:
            others.append(wires[0].Edges)
            continue
        face = Part.makeFace(wires, "Part::FaceMakerBullseye")
        out += face.Faces
    for loop in others:
        face = _tangent_filling(loop, keep) if tangent and keep else None
        out.append(face if face is not None else _filling(loop))
    return out


def _same_edge(a, b):
    if a.isSame(b):
        return True
    return abs(a.Length - b.Length) < 1e-7 and (a.CenterOfMass - b.CenterOfMass).Length < 1e-7


def _tangent_filling(loop, keep):
    """A filling surface through the loop, tangent (G1) to the keep face on each edge. Done with
    a Surface Filling in a hidden scratch document, which is how FreeCAD exposes OpenCascade's
    filling with face constraints; None if it fails (the caller falls back to a plain fill)."""
    import Part
    active = App.ActiveDocument
    tmp = None
    made = []
    try:
        tmp = scratchdoc.new("SWDeleteFaceFill")
        holder = tmp.addObject("Part::Feature", "Keep")
        made.append(holder)
        holder.Shape = Part.Compound(keep)
        held = holder.Shape
        edges, faces = [], []
        for e in loop:
            # sortEdges can hand back rebuilt edges, so match by place as well as by identity
            i = next(k for k, x in enumerate(held.Edges) if _same_edge(x, e))
            j = next(k for k, x in enumerate(held.Faces) if any(y.isSame(held.Edges[i]) for y in x.Edges))
            edges.append((holder, "Edge%d" % (i + 1)))
            faces.append("Face%d" % (j + 1))
        fill = tmp.addObject("Surface::Filling", "Fill")
        made.append(fill)
        fill.BoundaryEdges = edges
        fill.BoundaryFaces = faces
        fill.BoundaryOrder = [1] * len(edges)  # 1 = G1, tangent
        tmp.recompute()
        if not fill.isValid() or fill.Shape.isNull() or not fill.Shape.Faces:
            return None
        return fill.Shape.Faces[0].copy()
    except Exception:
        return None
    finally:
        scratchdoc.close_temporary(tmp, *made)
        scratchdoc.restore_active(active, tmp)


def _filling(loop):
    """A surface through a loop that isn't flat: a filling surface on the ordered edges, or for
    two curves joined by two straight edges (a deleted fillet) the ruled surface between them."""
    import Part
    edges = Part.__sortEdges__(loop)
    try:
        face = Part.makeFilledFace(edges)
        if face.isValid() and face.Area > 1e-9:
            return face
    except Exception as _fw_err:
        _fw_log("deleteface.py:165", _fw_err)
    curved = [e for e in edges if not isinstance(e.Curve, Part.Line)]
    if len(edges) == 4 and len(curved) == 2:
        return Part.makeRuledSurface(curved[0], curved[1])
    raise RuntimeError("The gap left by these faces could not be filled")


def delete_faces(base, faces, option, tangent=False):
    ""
    import Part
    if not faces:
        return base
    if option == "Delete and Patch":
        result = base.defeaturing(faces)
        unchanged = len(result.Faces) == len(base.Faces) and abs(result.Volume - base.Volume) < 1e-9
        if result.isNull() or unchanged:
            raise RuntimeError("These faces can't be patched: the faces round them don't meet when grown. "
                               "Try Delete and Fill.")
        try:
            result = tidy(result)
        except Exception as _fw_err:
            _fw_log("deleteface.py:186", _fw_err)
        return result
    if base.ShapeType in ("Compound", "CompSolid") and base.Solids:
        # Isolate solids, but keep loose faces together so a surface made
        # from a compound of faces can still be sewn back into one body.
        children = base.childShapes()
        loose = [c for c in children if not c.Solids and c.Faces]
        surface = Part.makeCompound(loose) if loose else None
        on_surface = [f for f in faces if surface is not None and surface.findSubShape(f)[1] > 0]
        parts = []
        for child in children:
            if on_surface and not child.Solids and child.Faces:
                if surface is not None:
                    parts.append(delete_faces(surface, on_surface, option, tangent))
                    surface = None
                continue
            picked = [f for f in faces if child.findSubShape(f)[1] > 0]
            parts.append(delete_faces(child, picked, option, tangent) if picked else child)
        if base.ShapeType == "CompSolid" and option == "Delete and Fill":
            return Part.CompSolid(parts)
        return Part.makeCompound(parts)
    if option == "Delete and Fill":
        if base.ShapeType == "Solid" and len(base.Shells) > 1:
            # Cavity shells must retain their inward orientation. A repaired
            # shell comes back as a standalone, outward-facing solid.
            shells = []
            for shell in base.Shells:
                picked = [f for f in faces if shell.findSubShape(f)[1] > 0]
                if picked:
                    repaired = delete_faces(shell, picked, option, tangent).Shells[0]
                    if shell.Volume * repaired.Volume < 0:
                        repaired.reverse()
                    shell = repaired
                shells.append(shell)
            result = Part.Solid(Part.makeCompound(shells))
            if not result.isValid() or len(result.Shells) != len(shells):
                raise RuntimeError("The fill would damage an enclosed cavity")
            return result
    removed = {base.findSubShape(f)[1] for f in faces}
    if 0 in removed:
        raise RuntimeError("Reselect the face on the current body")
    keep = [f for i, f in enumerate(base.Faces, 1) if i not in removed]
    if not keep:
        raise RuntimeError("Every face would be deleted")
    if option == "Delete":
        shell = Part.Shell(keep) if len(keep) > 1 else keep[0]
        try:
            sewn = Part.Shape(shell).copy()
            from . import sewtol
            return sewtol.sew(sewn)
        except Exception:
            return shell
    if len(faces) == 1 and len(base.Solids) == 1 and len(base.Faces) == 8:
        from swfiles.delete_patch import close, cylinder_data, delete_face, stock_cap

        cylinders = [item for item in base.Faces if cylinder_data(item) is not None]
        if (len(cylinders) == 2 and all(close(item.BoundBox.ZLength, base.BoundBox.ZLength) for item in cylinders)
                and sum(isinstance(item.Surface, Part.Plane) for item in base.Faces) == 6):
            face = faces[0]
            if any(item.isSame(face) for item in cylinders) or (
                    tangent and stock_cap(base, face) and len(face.Wires) == 3):
                return delete_face(base, face, 3 if tangent else 2)
    # Delete and Fill
    fills = fill_faces(boundary_loops(keep), keep, tangent)
    from . import sewtol
    sewn = sewtol.joined(keep, fresh=fills)
    shells = [sh for sh in sewn.Shells if sh.isClosed()]
    if len(shells) != 1 or len(shells[0].Faces) != len(sewn.Faces):
        raise RuntimeError("The gap left by these faces could not be filled")
    solid = Part.Solid(shells[0])
    if solid.Volume < 0:
        solid.reverse()
    try:
        solid = tidy(solid)
    except Exception as _fw_err:
        _fw_log("deleteface.py:212", _fw_err)
    if not solid.isValid():
        solid.fix(1e-6, 1e-6, 1e-6)
    return solid


def lost_selection(obj):
    picked = obj.Faces
    return bool(picked and any("?" in sub for sub in picked[1]))


class DeleteFaceFeature:
    def FRAME_FROM(self, obj):
        return None if obj.TypeId.startswith("PartDesign::") else ("Faces",)       # a surface body's own

    def __init__(self, obj):
        self.setup(obj)
        obj.Proxy = self

    def setup(self, obj):
        if "Faces" not in obj.PropertiesList:
            obj.addProperty("App::PropertyLinkSub", "Faces", "Delete Face", "Faces to delete")
        if "Option" not in obj.PropertiesList:
            obj.addProperty("App::PropertyEnumeration", "Option", "Delete Face",
                            "Delete (leaves a surface body), Delete and Patch, or Delete and Fill")
            obj.Option = OPTIONS
            obj.Option = "Delete and Patch"
        if "TangentFill" not in obj.PropertiesList:
            obj.addProperty("App::PropertyBool", "TangentFill", "Delete Face",
                            "Delete and Fill: make the new face tangent to the faces round the hole")

    def mustExecute(self, obj):
        return lost_selection(obj) and obj.isValid() or ownframe.left_behind(obj)

    @ownframe.worked
    def execute(self, obj):
        if lost_selection(obj):
            import Part
            obj.Shape = Part.Shape()
            raise RuntimeError("Delete Face lost a face. Restore the previous step or reselect the face.")

        import Part
        if getattr(obj, "BaseFeature", None) is not None:
            base = obj.BaseFeature.Shape
        else:

            base = ownframe.shape(obj.Faces[0]) if obj.Faces is not None and obj.Faces[0] is not None else None
        if base is None or base.isNull():
            raise RuntimeError("Delete Face needs a part")
        if obj.Faces is None or not obj.Faces[1]:
            ownframe.put(obj, base)
            return
        source, subs = obj.Faces
        source_shape = ownframe.shape(source)
        selected = {}
        candidates = None
        for sub in subs:
            try:
                face = source_shape.getElement(sub.split(".")[-1])
            except Exception as err:
                raise RuntimeError("Delete Face cannot find " + sub) from err
            if face.ShapeType != "Face":
                raise RuntimeError("Delete Face needs a face")
            # A matching topological identity outranks geometry. Disjoint
            # concentric faces can have identical areas and centroids.
            number = base.findSubShape(face)[1]
            if number:
                selected[number] = face
                continue
            # A link to an earlier feature can refer to a copied face.
            if candidates is None:
                candidates = [(i, f, f.Area, f.CenterOfMass)
                              for i, f in enumerate(base.Faces, 1)]
            area, center = face.Area, face.CenterOfMass
            matches = [(i, f) for i, f, a, c in candidates
                       if abs(a - area) < 1e-7 and (c - center).Length < 1e-7]
            matches = [(i, f) for i, f in matches
                       if abs(f.common(face).Area - area) < 1e-7]
            if len(matches) != 1:
                raise RuntimeError("Reselect the face on the current body: " + sub)
            number, matched = matches[0]
            selected[number] = matched
        faces = [selected[i] for i in sorted(selected)]
        ownframe.put(obj, delete_faces(base, faces, obj.Option, obj.TangentFill))

    def onDocumentRestored(self, obj):
        self.setup(obj)
        if lost_selection(obj):
            import Part
            obj.Shape = Part.Shape()
        obj.Proxy = self

    def dumps(self):
        return None

    def loads(self, state):
        return None


class DeleteFaceView:
    def __init__(self, vobj):
        vobj.Proxy = self

    def attach(self, vobj):
        self.Object = vobj.Object

    def getIcon(self):
        return ""

    def claimChildren(self):
        return []

    def setEdit(self, vobj, mode=0):
        """Edit Feature: the page of the command, with what the feature has."""
        if mode != 0:
            return None
        obj = vobj.Object
        base = getattr(obj, "BaseFeature", None) or (obj.Faces[0] if obj.Faces else None)
        if base is None:
            return None
        inside = obj.TypeId.startswith("PartDesign::")
        body = next((p for p in obj.InList if p.TypeId == "PartDesign::Body"), None) if inside else None
        Gui.Control.showDialog(DeleteFacePanel(body, _picked_on(obj, base), None if inside else base, obj))
        return True

    def unsetEdit(self, vobj, mode=0):
        Gui.Control.closeDialog()
        return True

    def doubleClicked(self, vobj):
        return bool(Gui.getDocument(vobj.Object.Document.Name).setEdit(vobj.Object.Name))

    def dumps(self):
        return None

    def loads(self, state):
        return None


def _picked_on(obj, base):
    """The faces of the feature as face names of base, the part it works on. A pick can be on an earlier step
    whose face goes on unchanged. One that is not there (any more) is left out."""
    if not obj.Faces:
        return []
    source, subs = obj.Faces
    out = []
    for sub in subs:
        name = sub.split(".")[-1]
        if source is not base:
            try:
                face = source.Shape.getElement(name)
            except Exception:
                continue                # the face is lost
            number = base.Shape.findSubShape(face)[1]
            if not number:
                near = [i for i, f in enumerate(base.Shape.Faces, 1) if abs(f.Area - face.Area) < 1e-7
                        and (f.CenterOfMass - face.CenterOfMass).Length < 1e-7]
                if len(near) != 1:
                    continue
                number = near[0]
            name = "Face%d" % number
        elif "?" in name:
            continue
        if name not in out:
            out.append(name)
    return out


def _body(doc):
    try:
        body = Gui.ActiveDocument.ActiveView.getActiveObject("pdbody")
    except Exception:
        body = None
    if body is None:
        for sel in Gui.Selection.getSelectionEx():
            for parent in [sel.Object] + list(sel.Object.InList):
                if parent.TypeId == "PartDesign::Body":
                    return parent
        bodies = [o for o in doc.Objects if o.TypeId == "PartDesign::Body"]
        body = bodies[0] if len(bodies) == 1 else None
    return body


def free_source(obj):
    """The object itself when it is a body outside PartDesign with faces (a surface body)."""
    try:
        if obj is None or obj.TypeId.startswith(("Sketcher::", "App::", "PartDesign::")) or obj.Shape.isNull() \
                or not obj.Shape.Faces:
            return None
        if any(p.TypeId == "PartDesign::Body" for p in obj.InList):
            return None
        return obj
    except Exception as _fw_err:
        _fw_log("deleteface.py:323", _fw_err)
        return None


def make_free(source, faces, option="Delete", tangent=False):
    """Delete Face on a surface body: a new body without the faces; the original is hidden."""
    doc = source.Document
    doc.openTransaction("Delete Face")
    obj = doc.addObject("Part::FeaturePython", "DeleteFace")
    DeleteFaceFeature(obj)
    if App.GuiUp:
        DeleteFaceView(obj.ViewObject)
    obj.Label = naming.next_label(doc, "DeleteFace")
    obj.Option = option
    obj.TangentFill = bool(tangent)
    obj.Faces = (source, list(faces))
    doc.recompute()
    if not obj.isValid() or obj.Shape.isNull():
        msg = obj.getStatusString()
        doc.abortTransaction()
        doc.recompute()
        raise RuntimeError(msg)
    if App.GuiUp and source.ViewObject is not None:
        source.ViewObject.Visibility = False
    doc.commitTransaction()
    return obj


def make(body, faces, option="Delete and Patch", tangent=False):
    """Delete Face after the body's tip. faces = ["Face3", ...] of the tip."""
    doc = body.Document
    doc.openTransaction("Delete Face")
    obj = body.newObject(TYPE, "DeleteFace")
    DeleteFaceFeature(obj)
    if App.GuiUp:
        DeleteFaceView(obj.ViewObject)
    obj.Label = naming.next_label(doc, "DeleteFace")
    obj.Option = option
    obj.TangentFill = bool(tangent)
    obj.Faces = (obj.BaseFeature, list(faces))
    doc.recompute()
    if not obj.isValid():
        msg = obj.getStatusString()
        doc.abortTransaction()
        doc.recompute()
        raise RuntimeError(msg)
    doc.commitTransaction()
    return obj


class DeleteFaceForm(QtWidgets.QDialog):
    def __init__(self, count):
        super().__init__(Gui.getMainWindow())
        self.setWindowTitle("Delete Face")
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(QtWidgets.QLabel("%d face%s to delete" % (count, "" if count == 1 else "s")))
        box = QtWidgets.QGroupBox("Options")
        inner = QtWidgets.QVBoxLayout(box)
        self.buttons = []
        for name in OPTIONS:
            b = QtWidgets.QRadioButton(name)
            inner.addWidget(b)
            self.buttons.append(b)
        self.tangent = QtWidgets.QCheckBox("Tangent fill")
        self.tangent.setContentsMargins(18, 0, 0, 0)
        inner.addWidget(self.tangent)
        for b in self.buttons:
            b.toggled.connect(self._options)
        self.buttons[1].setChecked(True)
        self._options()
        lay.addWidget(box)
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _options(self, *args):

        self.tangent.setVisible(self.buttons[2].isChecked())
        if hasattr(self, "preview_box"):
            self._preview()

    def option(self):
        return next(b.text() for b in self.buttons if b.isChecked())


def _params():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks")


def _view_widget():
    try:
        from . import shell
        return shell.shell().view_widget()
    except Exception:
        return None


def _smooth(fa, fb, edge):
    """The two faces meet tangent along the edge (their normals agree at its middle)."""
    try:
        mid = edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2.0)
        na = fa.normalAt(*fa.Surface.parameter(mid))
        nb = fb.normalAt(*fb.Surface.parameter(mid))
        return abs(abs(na.dot(nb)) - 1.0) < 1e-3
    except Exception:
        return False


class DeleteFacePanel:
    ""


    def __init__(self, body, faces=(), source=None, edited=None):
        self.edited = edited           # Edit Feature: the feature the page is about
        self.body = body
        self.source = source            # a surface body (no PartDesign tip): its faces are deleted
        self.doc = body.Document if body is not None else (source.Document if source is not None else App.ActiveDocument)
        self.faces = list(faces)
        page = QtWidgets.QWidget()
        page.setWindowTitle("Selections")
        page.setProperty("swstyle_pm_title", "Delete Face")
        page.setProperty("swstyle_pm_icon", "FEATURES_DELETE_FACE")
        lay = QtWidgets.QVBoxLayout(page)

        self.list = QtWidgets.QListWidget()
        self.list.setObjectName("SWStyle_DeleteFaces")
        self.list.setToolTip("Faces to delete")
        self.list.setMaximumHeight(80)
        pmboxes.mark(self.list, True)
        pmboxes.bind(self.list, remove=self._drop_face)
        lay.addWidget(self.list)
        self.toolbar_box = QtWidgets.QCheckBox("Show selection toolbar")
        self.toolbar_box.setObjectName("SWStyle_DeleteFace_SelectionToolbar")
        self.toolbar_box.setChecked(_params().GetBool("DeleteFaceSelectionToolbar", True))
        self.toolbar_box.toggled.connect(self._toolbar_toggled)
        lay.addWidget(self.toolbar_box)
        lay.addStretch(1)
        options = QtWidgets.QWidget()
        options.setWindowTitle("Options")
        inner = QtWidgets.QVBoxLayout(options)
        self.buttons = []
        for name in OPTIONS:
            b = QtWidgets.QRadioButton(name)
            b.setObjectName("SWStyle_DeleteFace_" + name.replace(" ", ""))
            inner.addWidget(b)
            self.buttons.append(b)
        self.tangent = QtWidgets.QCheckBox("Tangent fill")
        self.tangent.setObjectName("SWStyle_DeleteFace_TangentFill")
        inner.addWidget(self.tangent)
        self.preview_box = QtWidgets.QCheckBox("Show preview")
        self.preview_box.setObjectName("SWStyle_DeleteFace_ShowPreview")
        self.preview_box.setChecked(_params().GetBool("DeleteFaceShowPreview", False))
        self.preview_box.toggled.connect(self._preview_toggled)
        inner.addWidget(self.preview_box)

        self.message = QtWidgets.QLabel("")
        self.message.setWordWrap(True)
        self.message.setVisible(False)
        inner.addWidget(self.message)
        self._preview_node = None
        self.strip = None
        for b in self.buttons:
            b.toggled.connect(self._options)
        self.tangent.toggled.connect(lambda _on: self._preview())

        self.buttons[0 if body is None or body.Tip is None else 1].setChecked(True)
        self._shown = []
        if edited is not None:
            self._start_edit()
        self.form = [page, options]
        try:
            from . import selectiontoolbar
            view = _view_widget()
            self.strip = selectiontoolbar.Strip(self, view) if view is not None else None
        except Exception:
            self.strip = None
        self._show()
        if edited is not None and self._lost:
            self._say("%d of the faces to delete %s missing. Select %s again." % (
                self._lost, "is" if self._lost == 1 else "are", "it" if self._lost == 1 else "them"))
        Gui.Selection.addObserver(self)
        try:
            # Faces to delete: a click by a face's edge stays on the face
            from . import facehover

            def faces_page(me):
                f = me.form[0] if isinstance(me.form, list) else me.form
                return f.isVisible()
            facehover.faces_only(self, faces_page)
        except Exception:
            pass

    # -------------------------------------------------------------- Edit Feature
    def _start_edit(self):
        """The page of a feature that is there: its option and faces, on the part as it was before it."""
        obj = self.edited
        if not self.doc.HasPendingTransaction:
            self.doc.openTransaction("Edit " + obj.Label)
        self._had = list(self.faces)
        self._lost = max(0, len(obj.Faces[1]) - len(self.faces)) if obj.Faces else 0
        self.tangent.setChecked(bool(obj.TangentFill))
        self.buttons[OPTIONS.index(obj.Option)].setChecked(True)
        steps = [f for f in self.body.Group if f.isDerivedFrom("PartDesign::Feature")] if self.body is not None \
            else [self.source, obj]
        self._shown = [(f, bool(f.ViewObject.Visibility)) for f in steps]
        for f in steps:
            if f is not self.base:
                f.ViewObject.Visibility = False
        self.base.ViewObject.Visibility = True
        Gui.Selection.clearSelection()

    def _say(self, text):
        self.message.setText(text)
        self.message.setStyleSheet("color: #c00000;")
        self.message.setVisible(True)

    def _store(self):
        """OK of Edit Feature: the feature takes what the page says. False when that cannot be built; the
        page stays open and says why."""
        obj = self.edited
        if obj.Option != self.option():
            obj.Option = self.option()
        if bool(obj.TangentFill) != self.tangent.isChecked():
            obj.TangentFill = self.tangent.isChecked()
        if self.faces != self._had or self._lost:
            obj.Faces = (self.base, list(self.faces))
        obj.recompute()
        if not obj.isValid():
            self._say(obj.getStatusString())
            return False
        self.doc.recompute()
        self.doc.commitTransaction()
        return True

    # -------------------------------------------------------------- selection toolbar
    # selectiontoolbar.Strip talks to its panel through base / items / update() / selection_sets()
    @property
    def base(self):
        if self.edited is not None and self.source is None:
            return self.edited.BaseFeature
        return self.source if self.source is not None else (self.body.Tip or self.body)

    @property
    def items(self):
        return self.faces

    def update(self):
        self._show()

    set_unit = "Faces"

    def selection_sets(self, sub):
        ""
        shape = self.base.Shape
        try:
            face = shape.getElement(sub)
        except Exception:
            return []
        if face.ShapeType != "Face":
            return []
        start = shape.findSubShape(face)[1] - 1
        cache = getattr(self, "_face_graph", None)
        if cache is not None and shape.isEqual(cache[0]):
            _, neighbours, tangent_to = cache
        else:
            index = shape.Faces
            # Index each face boundary once. A periodic seam belongs to one face.
            by_edge = {}
            for i, f in enumerate(index):
                for edge in f.Edges:
                    by_edge.setdefault(shape.findSubShape(edge)[1], set()).add(i)
            neighbours, tangent_to = {}, {}
            for number, e in enumerate(shape.Edges, 1):
                owners = by_edge.get(number, ())
                if len(owners) != 2:
                    continue
                a, b = owners
                neighbours.setdefault(a, set()).add(b)
                neighbours.setdefault(b, set()).add(a)
                if _smooth(index[a], index[b], e):
                    tangent_to.setdefault(a, set()).add(b)
                    tangent_to.setdefault(b, set()).add(a)
            self._face_graph = shape, neighbours, tangent_to
        seen, todo = {start}, [start]
        while todo:
            for n in tangent_to.get(todo.pop(), ()):
                if n not in seen:
                    seen.add(n)
                    todo.append(n)
        out = []
        tangent = sorted(seen - {start})
        if tangent:
            out.append(("feature", "Tangent faces", ["Face%d" % (i + 1) for i in [start] + tangent]))
        near = sorted(neighbours.get(start, ()))
        if near:
            out.append(("outside", "Adjacent faces", ["Face%d" % (i + 1) for i in near]))
        return out

    def _toolbar_toggled(self, on):
        _params().SetBool("DeleteFaceSelectionToolbar", on)
        if self.strip is not None:
            if on and self.faces:
                self.strip.show_for(self.faces[-1])
            else:
                self.strip.close_strip()

    # -------------------------------------------------------------- preview
    def _preview_toggled(self, on):
        _params().SetBool("DeleteFaceShowPreview", on)
        self._preview()

    def _clear_preview(self):
        node, self._preview_node = self._preview_node, None
        if node is None:
            return
        try:
            from . import scenedetach; scenedetach.detach_later(Gui.ActiveDocument.ActiveView.getSceneGraph(), node)   # issue #17: not mid-traversal
        except Exception as _fw_err:
            _fw_log("deleteface.py:570", _fw_err)

    def _preview(self):
        """Show preview: the part as it will be, drawn over the model in yellow."""
        self._clear_preview()
        self.message.setVisible(False)
        if not self.preview_box.isChecked() or not self.faces:
            return
        try:
            base = self.base.Shape
            picked = []
            for f in self.faces:
                try:
                    picked.append(base.getElement(f))
                except Exception as _fw_err:
                    _fw_log("deleteface.py:585", _fw_err)
            tangent = self.option() == OPTIONS[2] and self.tangent.isChecked()
            shape = delete_faces(base, picked, self.option(), tangent)
            from pivy import coin
            inp = coin.SoInput()
            inp.setBuffer(shape.writeInventor())
            geo = coin.SoDB.readAll(inp)
            if geo is None:
                return
            sep = coin.SoSeparator()
            pick = coin.SoPickStyle()
            pick.style = coin.SoPickStyle.UNPICKABLE
            sep.addChild(pick)
            mat = coin.SoMaterial()
            mat.diffuseColor = (0.95, 0.85, 0.2)
            mat.transparency = 0.35
            mat.setOverride(True)
            sep.addChild(mat)
            where = ownframe.holder(self.base)      # the faces are in the body's coordinates, the view shows the document's
            place = coin.SoTransform()
            place.translation.setValue(*where.Base)
            place.rotation.setValue(*where.Rotation.Q)
            sep.addChild(place)
            sep.addChild(geo)
            Gui.ActiveDocument.ActiveView.getSceneGraph().addChild(sep)
            self._preview_node = sep
        except Exception as error:
            self.message.setText(str(error))
            self.message.setStyleSheet("color: #c00000;")
            self.message.setVisible(True)

    def _options(self, *args):

        self.tangent.setVisible(self.buttons[2].isChecked())
        if hasattr(self, "preview_box"):
            self._preview()

    def option(self):
        return next(b.text() for b in self.buttons if b.isChecked())

    def _drop_face(self, row):
        ""
        if 0 <= row < len(self.faces):
            del self.faces[row]
            self._show()
            if self.faces:
                self.list.setCurrentRow(min(row, len(self.faces) - 1))

    def _show(self):
        self.list.clear()
        holder = self.base
        for i, f in enumerate(self.faces):
            item = QtWidgets.QListWidgetItem("Face<%d>" % (i + 1))
            item.setToolTip("%s@%s" % (f, holder.Label))
            self.list.addItem(item)
        if hasattr(self, "preview_box"):
            self._preview()

    def _gone(self):
        """The PM was closed some other way: stop listening."""
        if Gui.Control.activeDialog():
            return False
        try:
            Gui.Selection.removeObserver(self)
        except Exception as _fw_err:
            _fw_log("deleteface.py:645", _fw_err)
        return True

    def addSelection(self, doc, name, sub, pnt):
        if doc != self.doc.Name or self._gone():
            return
        if self.edited is not None:
            if name not in (self.base.Name, getattr(self.body, "Name", "")):
                return              # a face of another body
        elif self.body is None or self.body.Tip is None:
            picked = free_source(self.doc.getObject(name))
            if picked is None or (self.source is not None and picked is not self.source and self.faces):
                return
            self.source = picked
        face = sub.split(".")[-1]
        if face.startswith("Face"):
            from . import safe_later as _sl; _sl.later(0, lambda: self._picked(face, True), self, "toolbar_box")

    def removeSelection(self, doc, name, sub):
        if doc != self.doc.Name or self._gone():
            return
        face = sub.split(".")[-1]
        if face.startswith("Face"):
            from . import safe_later as _sl; _sl.later(0, lambda: self._picked(face, False), self, "toolbar_box")

    def _picked(self, face, add):
        if add and face not in self.faces:
            self.faces.append(face)
        elif not add and face in self.faces:
            self.faces.remove(face)         # a second click on a picked face takes it out
        self._show()
        if self.strip is not None:
            if add and self.toolbar_box.isChecked():
                self.strip.show_for(face)
            else:
                self.strip.close_strip()

    def getStandardButtons(self):
        return QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel

    def _close(self):
        try:
            Gui.Selection.removeObserver(self)
        except Exception as _fw_err:
            _fw_log("deleteface.py:686", _fw_err)
        self._clear_preview()
        if self.strip is not None:
            try:
                self.strip.remove()
            except Exception as _fw_err:
                _fw_log("deleteface.py:692", _fw_err)
            self.strip = None
        if self.edited is not None:
            for f, on in sorted(self._shown, key=lambda row: row[1]):       # the one that shows comes last
                try:
                    if f.ViewObject.Visibility != on:
                        f.ViewObject.Visibility = on
                except Exception as _fw_err:
                    _fw_log("deleteface.py:shown", _fw_err)
            Gui.getDocument(self.doc.Name).resetEdit()
        Gui.Control.closeDialog()

    def accept(self):
        if not self.faces:
            self.message.setText("Select the faces to delete.")
            self.message.setStyleSheet("color: #c00000;")
            self.message.setVisible(True)
            return False
        self._clear_preview()
        if self.edited is not None:
            try:
                if not self._store():
                    return False
            except Exception as error:
                self._say(str(error))
                return False
            self._close()
            return True
        try:
            tangent = self.option() == OPTIONS[2] and self.tangent.isChecked()
            if self.source is not None:
                make_free(self.source, self.faces, self.option(), tangent)
            else:
                make(self.body, self.faces, self.option(), tangent)
        except Exception as error:
            self.message.setText(str(error))
            self.message.setStyleSheet("color: #c00000;")
            self.message.setVisible(True)
            return False
        self._close()
        return True

    def reject(self):
        if self.edited is not None:
            self.doc.abortTransaction()
            self.doc.recompute()
        self._close()
        return True


def delete_face_command():
    doc = App.ActiveDocument
    body = _body(doc) if doc is not None else None
    faces, source = [], None
    for sel in Gui.Selection.getSelectionEx():
        found = [s.split(".")[-1] for s in sel.SubElementNames if s.split(".")[-1].startswith("Face")]
        free = free_source(sel.Object)
        if free is not None and found and (body is None or body.Tip is None):
            source = source or free
            if free is not source:
                continue
        faces += found
    if source is not None or (doc is not None and (body is None or body.Tip is None)
                              and any(free_source(o) for o in doc.Objects)):

        panel = DeleteFacePanel(body, faces if source is not None else [], source)
        Gui.Control.showDialog(panel)
        return panel
    if body is None or body.Tip is None:
        QtWidgets.QMessageBox.information(Gui.getMainWindow(), "Delete Face",
                                          "Delete Face works on a part body: make or open a part first.")
        return None
    panel = DeleteFacePanel(body, faces)
    Gui.Control.showDialog(panel)
    return panel


class _Cmd:
    def GetResources(self):
        return {"MenuText": "Delete Face",
                "ToolTip": "Deletes faces of the part: leave it open, patch the gap, or fill it."}

    def Activated(self):
        delete_face_command()

    def IsActive(self):
        doc = App.ActiveDocument
        return doc is not None and not Gui.Control.activeDialog() and \
            any(o.TypeId == "PartDesign::Body" or free_source(o) is not None for o in doc.Objects)


_installed = False


def install():
    global _installed
    if _installed:
        return
    if Gui.Command.get(COMMAND) is None:
        Gui.addCommand(COMMAND, _Cmd())
    _installed = True
