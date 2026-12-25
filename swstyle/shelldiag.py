# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Error Diagnostics group on the Shell page: shown when the shell could not be made. It finds
the tightest curve on the part or on the faces that are curved tighter than their wall, shows a mesh or a
curvature map on them, and goes to Offset Surface with those faces picked. Switch ShellDiagnostics (on)."""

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

TITLE = "Error Diagnostics"
ENTIRE, FAILURE = "Entire body", "Failure faces"
SAMPLES = (0.02, 0.26, 0.5, 0.74, 0.98)     # where a face is measured along its u and v


def on():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("ShellDiagnostics", True)
    except Exception:
        return True


def tightest(face):
    """((radius, point) of the tightest outward curve, the same of the tightest hollow) on a face of a solid;
    None where it has none."""
    bulge = hollow = None
    if type(face.Surface).__name__ == "Plane":
        return None, None
    out = -1.0 if face.Orientation == "Reversed" else 1.0       # curvature is told against the surface's own normal
    u0, u1, v0, v1 = face.ParameterRange
    for a in SAMPLES:
        for b in SAMPLES:
            u, v = u0 + a * (u1 - u0), v0 + b * (v1 - v0)
            try:
                if not face.isPartOfDomain(u, v):
                    continue
                for k in face.curvatureAt(u, v):
                    k *= out
                    if k < -1e-9 and (bulge is None or -1.0 / k < bulge[0]):
                        bulge = (-1.0 / k, face.valueAt(u, v))
                    elif k > 1e-9 and (hollow is None or 1.0 / k < hollow[0]):
                        hollow = (1.0 / k, face.valueAt(u, v))
            except Exception:
                continue
    return bulge, hollow


def scan(shape, wall_of, outward):
    """[(name, face, radius, point, too tight for its wall)] of the curved faces. An inward wall cannot follow a
    bulge tighter than itself, an outward one a hollow. wall_of(name): its thickness, None for a removed face."""
    rows = []
    for i, face in enumerate(shape.Faces, 1):
        name = "Face%d" % i
        bulge, hollow = tightest(face)
        most = min((x for x in (bulge, hollow) if x is not None), key=lambda x: x[0], default=None)
        if most is None:
            continue
        wall, side = wall_of(name), hollow if outward else bulge
        tight = wall is not None and side is not None and side[0] <= wall + 1e-9
        rows.append((name, face) + (side if tight else most) + (tight,))
    return rows


class Group(QtCore.QObject):
    """The group's widgets and what they draw, for one Shell page."""

    def __init__(self, panel, box):
        super().__init__(box)
        self.panel, self.box, self.rows, self.key = panel, box, None, None
        lay = box.layout()
        lay.addWidget(QtWidgets.QLabel("Diagnosis scope:", box))
        self.entire = QtWidgets.QRadioButton(ENTIRE, box)
        self.failure = QtWidgets.QRadioButton(FAILURE, box)
        self.entire.setObjectName("SWShellDiagEntire")
        self.failure.setObjectName("SWShellDiagFailure")
        self.entire.setToolTip("Look for the tightest curve on the whole part")
        self.failure.setToolTip("Look only at the faces that are curved tighter than their wall")
        self.entire.setChecked(True)
        self.check = QtWidgets.QPushButton("Check body/faces", box)
        self.check.setObjectName("SWShellDiagCheck")
        self.check.setAutoDefault(False)
        self.check.setToolTip("Find the smallest radius of curvature and mark it on the part")
        self.answer = QtWidgets.QLabel("", box)
        self.answer.setObjectName("SWShellDiagAnswer")
        self.answer.setWordWrap(True)
        self.answer.hide()
        self.mesh = QtWidgets.QCheckBox("Display mesh", box)
        self.mesh.setObjectName("SWShellDiagMesh")
        self.mesh.setToolTip("Draw a mesh along the faces")
        self.curvature = QtWidgets.QCheckBox("Display curvature", box)
        self.curvature.setObjectName("SWShellDiagCurvature")
        self.curvature.setToolTip("Colour the faces by their curvature: black is flat, red is tight")
        self.offset = QtWidgets.QPushButton("Go to offset surface", box)
        self.offset.setObjectName("SWShellDiagOffset")
        self.offset.setAutoDefault(False)
        self.offset.setToolTip("Close Shell and offset these faces as a surface")
        for w in (self.entire, self.failure, self.check, self.answer, self.mesh, self.curvature, self.offset):
            lay.addWidget(w)
        self.entire.toggled.connect(lambda on: self._scope())
        self.check.clicked.connect(self.run)
        self.mesh.toggled.connect(lambda on: self._draw())
        self.curvature.toggled.connect(lambda on: self._draw())
        self.offset.clicked.connect(self.go_to_offset)

    # --- what is looked at
    def _measured(self):
        p = self.panel
        shape = p.base.Shape
        key = (shape.hashCode(), tuple(p.items), tuple(map(tuple, p.multi)), p.thickness.value(), p.outward.isChecked())
        if self.rows is None or self.key != key:
            multi, removed = dict(p.multi), set(p.items)
            QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
            try:
                self.rows = scan(shape, lambda n: None if n in removed else multi.get(n, p.thickness.value()),
                                 p.outward.isChecked())
            finally:
                QtWidgets.QApplication.restoreOverrideCursor()
            self.key = key
        return self.rows

    def faces(self):
        """The faces of the scope."""
        if self.failure.isChecked():
            return [r[1] for r in self._measured() if r[4]]
        return list(self.panel.base.Shape.Faces)

    def run(self):
        from .filletpm import _LengthSpin
        rows = self._measured()
        tight = [r for r in rows if r[4]]
        shown = tight if self.failure.isChecked() else rows
        size = _LengthSpin.text_of
        calls = []
        if shown:
            name, _face, radius, point, _t = min(shown, key=lambda r: r[2])
            text = "Smallest radius of curvature: %s, on %s." % (size(radius), name)
            calls = [(point, "Radius: %s" % size(radius), (70, 60), "right")]
        elif self.failure.isChecked():
            text = "No face is curved tighter than its wall."
        else:
            text = "The part has no curved faces."
        if tight:
            text += " %s curved tighter than %s wall." % (("1 face is", "its") if len(tight) == 1 else
                                                          ("%d faces are" % len(tight), "their"))
        else:
            text += " The walls probably run into each other: try a smaller thickness."
        self.answer.setText(text)
        self.answer.show()
        self._mark(calls)

    # --- drawing
    def _mark(self, calls):
        overlay = self.panel.overlay
        if calls or getattr(overlay, "shell_diag", None) is not None:
            overlay.show_callouts([], None, calls, layer="shell_diag")

    def _scope(self):
        self.answer.hide()
        self._mark([])
        self._draw()

    def _draw(self):
        overlay = self.panel.overlay
        want = self.mesh.isChecked() or self.curvature.isChecked()
        if overlay.root is None or (not want and getattr(overlay, "shell_look", None) is None):
            return
        sep = overlay._layer("shell_look")
        if not want:
            return
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
        try:
            faces = self.faces()
            if self.curvature.isChecked():
                _curvature(sep, faces)
            if self.mesh.isChecked():
                _mesh(sep, faces, self.curvature.isChecked())
        except Exception as _fw_err:
            _fw_log("shelldiag.py:draw", _fw_err)
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()

    # --- the page
    def refresh(self):
        """After every build of the page: the group is there only while the shell fails."""
        from .filletpm import box_visible
        p = self.panel
        failed = on() and not p.ok and p.message.text() and not p.missing() and p.base is not None \
            and not (p._manual_shell and p._request is None) and not p._error_waits() and not p._late()
        box_visible(self.box, bool(failed))
        self.rows = None
        self.answer.hide()
        self._mark([])
        if not failed:
            for w in (self.mesh, self.curvature):
                blocked = w.blockSignals(True)
                w.setChecked(False)
                w.blockSignals(blocked)
        self._draw()

    def go_to_offset(self):
        """The faces go to Offset Surface, at the shell's thickness and side; Shell is left without a feature."""
        p = self.panel
        names = [r[0] for r in self._measured() if r[4]] if self.failure.isChecked() else \
            ["Face%d" % i for i in range(1, p.base.Shape.countElement("Face") + 1) if "Face%d" % i not in p.items]
        if not names:
            self.answer.setText("No face is curved tighter than its wall: choose Entire body to offset every face.")
            self.answer.show()
            return
        doc, base = p.doc.Name, p.base.Name
        distance, outward = p.thickness.value(), p.outward.isChecked()
        p.reject()
        QtCore.QTimer.singleShot(0, lambda: _offset(doc, base, names, distance, outward))


def _offset(doc, base, names, distance, outward, tries=20):
    if Gui.Control.activeDialog() and tries > 0:
        QtCore.QTimer.singleShot(50, lambda: _offset(doc, base, names, distance, outward, tries - 1))
        return
    from . import surfacepms
    try:
        Gui.Selection.clearSelection()
        for name in names:
            Gui.Selection.addSelection(doc, base, name)
        if surfacepms.start("SurfaceOffset") is None:
            return
        window = Gui.getMainWindow()        # through the page's own boxes, so it shows what it builds
        window.findChild(QtWidgets.QDoubleSpinBox, "SWSurfDistance").setValue(distance)
        window.findChild(QtWidgets.QToolButton, "SWSurfFlip").setChecked(not outward)
    except Exception as _fw_err:
        _fw_log("shelldiag.py:offset", _fw_err)


def _mesh(sep, faces, light):
    from pivy import coin
    from . import curvdisplay
    lines = curvdisplay.mesh_lines(_Faces(faces))
    points = [tuple(p) for line in lines for p in line]
    if not points:
        return
    colour, style, coords, strips = coin.SoBaseColor(), coin.SoDrawStyle(), coin.SoCoordinate3(), coin.SoLineSet()
    colour.rgb = (0.85, 0.85, 0.85) if light else curvdisplay.MESH_COLOUR      # light on the curvature colours
    style.lineWidth = 1
    coords.point.setValues(0, len(points), points)
    strips.numVertices.setValues(0, len(lines), [len(line) for line in lines])
    node = coin.SoSeparator()
    for n in (colour, style, coords, strips):
        node.addChild(n)
    sep.addChild(node)


class _Faces:
    def __init__(self, faces):
        self.Faces = faces


def _curvature(sep, faces):
    from pivy import coin
    from . import evaluate2
    from .filletpm import _face_mesh
    for face in faces:
        if type(face.Surface).__name__ == "Plane":
            points, triangles = _face_mesh(face)
            colours = [evaluate2.curvature_colour(0.0)]
        else:
            points, triangles, colours = evaluate2._curvature_mesh(_Faces([face]), evaluate2.level_of_detail())[0]
        node, model, offset = coin.SoSeparator(), coin.SoLightModel(), coin.SoPolygonOffset()
        model.model = coin.SoLightModel.BASE_COLOR
        offset.factor = offset.units = -1.0
        depth = coin.SoDepthBuffer()
        depth.write = False         # over the part's own faces, yet not over the mesh lines drawn on them after
        bind = coin.SoMaterialBinding()
        bind.value = coin.SoMaterialBinding.OVERALL if len(colours) == 1 else coin.SoMaterialBinding.PER_VERTEX_INDEXED
        colour, coords, mesh = coin.SoBaseColor(), coin.SoCoordinate3(), coin.SoIndexedFaceSet()
        colour.rgb.setValues(0, len(colours), colours)
        coords.point.setValues(0, len(points), [(p.x, p.y, p.z) for p in points])
        index = [i for t in triangles for i in (*t, -1)]
        mesh.coordIndex.setValues(0, len(index), index)
        for n in (model, offset, depth, colour, bind, coords, mesh):
            node.addChild(n)
        sep.addChild(node)
