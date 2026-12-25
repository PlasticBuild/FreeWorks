# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks Evaluate tools built on Part shapes: Section Properties, Interference Detection,
Draft Analysis, Geometry Analysis, Performance Evaluation, Symmetry Check and Check.

Each tool is a FreeCAD command (SWStyle_<Name>) with a small report window in the layout of
the SolidWorks dialog or PropertyManager named in its docstring (SolidWorks 2024 help, see
reverse-engineering/03-buttons/BUTTONS.md). Face colours a tool shows are put back when its
window closes; nothing is added to the document.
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

import math
import time

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtGui, QtWidgets

from .widgets import ui_font

COMMANDS = {}


def command(name, menu, tip):
    def wrap(func):
        COMMANDS[name] = (menu, tip, func)
        return func
    return wrap


# ------------------------------------------------------------------ shared helpers
def _solids_of(obj):
    shape = getattr(obj, "Shape", None)
    if shape is None or not hasattr(shape, "isNull") or shape.isNull():   # a FEM mesh's Shape is a link, not a shape
        return []
    try:
        return list(shape.Solids)
    except Exception as _fw_err:
        _fw_log("evaluate.py:50", _fw_err)
        return []


def _shown_broken(doc):
    """Names of the parts hidden only because a Model Break View shows them broken."""
    try:
        from . import modelbreak
        return {o.Source.Name for o in modelbreak.breaks(doc) if o.Active and o.Source is not None}
    except Exception:
        return set()


_BESIDE = ("EndCap", "Gusset", "ConnectionElement", "ConnectionPattern", "WeldBead")
_COPIED = ("WeldMirrorSource", "WeldPatternSource")


def made_of(obj):
    """The solids of its file that a body went into. An end cap, a gusset, a connection element, a weld bead and a mirrored
    or patterned copy link to a body too, but stand beside it: it stays a body of its own. So does a member with the
    holes of a connection element: it is made of the member (TrimmedBody), not of the element."""
    def beside(p):
        kind = type(getattr(p, "Proxy", None)).__name__
        return kind in _BESIDE or kind == "ConnectionCut" and p.TrimmedBody is not obj or \
            any(c in p.PropertiesList for c in _COPIED)
    return [p for p in obj.InList if p.Document is obj.Document and p.TypeId != "App::Part" and _solids_of(p) and
            not beside(p)]


def part_containers(obj):
    """The Part containers obj is in, the innermost first (an imported file with several solids is one, and so is a part
    with several bodies that goes into an assembly whole). Their shape is that of what they hold: counted beside it,
    every solid is there twice."""
    out, group = [], obj.getParentGeoFeatureGroup()
    while group is not None and group.TypeId == "App::Part":
        out.append(group)
        group = group.getParentGeoFeatureGroup()
    return out


def in_place(obj):
    """A body of a part, where its Part containers put it (its own Shape leaves their place out)."""
    from .massprops import _in_place
    return _in_place(obj, part_containers(obj))


def in_an_assembly(containers):
    """These Part containers are, or are linked as, a component of an assembly in their own document: it shows them."""
    for box in containers:
        for user in box.InList:
            if user.Document is box.Document and (user.TypeId == "Assembly::AssemblyObject" or
                                                  user.isDerivedFrom("App::Link") and user.LinkedObject is box and
                                                  getattr(user.getParentGeoFeatureGroup(), "TypeId", "") ==
                                                  "Assembly::AssemblyObject"):
                return True
    return False


def placed(objs):
    """These bodies where their Part containers put them. A list saved by an older version, and that of a point that follows its
    bodies, has the containers beside what they hold: those don't count."""
    from .massprops import _in_place
    inside = [part_containers(obj) for obj in objs]
    boxes = {box.Name for found in inside for box in found}
    return [_in_place(obj, found) for obj, found in zip(objs, inside) if obj.Name not in boxes]


def visible_bodies(doc=None):
    """Top-level visible objects with solids: bodies, Part features not used by a body. What is in a Part container
    stands for itself, the container doesn't count beside it."""
    doc = doc or App.ActiveDocument
    out = []
    if doc is None:
        return out
    broken = _shown_broken(doc)
    for obj in doc.Objects:
        if obj.TypeId == "App::Part" or not _solids_of(obj):
            continue
        vo = getattr(obj, "ViewObject", None)
        if vo is not None and not vo.Visibility and obj.Name not in broken:
            continue
        inside = part_containers(obj)
        if inside and (not all(box.Visibility for box in inside) or in_an_assembly(inside)):
            continue
        # a feature inside a body: the body stands for it
        if any(p.isDerivedFrom("PartDesign::Body") for p in obj.InList):
            continue
        if made_of(obj):
            continue
        out.append(obj)
    return out


def picked_or_visible():
    picked = []
    for sel in Gui.Selection.getSelectionEx():
        obj = sel.Object
        body = obj.getParentGeoFeatureGroup() if hasattr(obj, "getParentGeoFeatureGroup") else None
        if body is not None and body.isDerivedFrom("PartDesign::Body"):
            obj = body
        if obj not in picked and _solids_of(obj):
            picked.append(obj)
    return picked or visible_bodies()


def _jacobi(m):
    from .massprops import _jacobi as jac
    return jac(m)


def _f(v, n=2):
    return ("%%.%df" % n) % v


# ------------------------------------------------------------------ the document's units
# SolidWorks shows the Evaluate tools' lengths, areas and volumes in the document's units (Document
# Properties > Units); the computing stays in mm. unitspage.length_unit gives the unit.
POWER_MARK = {1: "", 2: "\u00b2", 3: "\u00b3"}


def doc_unit(doc=None):
    """(symbol, mm per unit) of the active part's length unit; ("mm", 1.0) when it cannot be read."""
    try:
        from . import unitspage
        sym, mm = unitspage.length_unit(doc or App.ActiveDocument)
        return sym, float(mm)
    except Exception as _fw_err:
        _fw_log("evaluate.py:doc_unit", _fw_err)
        return "mm", 1.0


def unit_name(power=1, doc=None):
    return doc_unit(doc)[0] + POWER_MARK[power]


def in_doc(v, power=1, doc=None):
    """A value in mm (mm^2, mm^3) in the document's unit."""
    return v / doc_unit(doc)[1] ** power


def len_text(v, power=1, n=3, doc=None, fmt=None):
    """A length (area, volume) in mm as text in the document's unit: "0.039 in"."""
    return (fmt or "%%.%df" % (n + (1 if doc_unit(doc)[1] > 1.0 else 0))) % in_doc(v, power, doc) + " " + unit_name(power, doc)


def unit_spin(spin, power=1, doc=None):
    """A spin box made in mm shown in the document's unit; mm_of(spin) reads it back in mm."""
    sym, mm = doc_unit(doc)
    k = mm ** power
    spin.setProperty("swmm", k)
    if k == 1.0:
        return spin
    v, lo, hi = spin.value(), spin.minimum(), spin.maximum()
    spin.blockSignals(True)
    try:
        spin.setDecimals(spin.decimals() + (1 if power == 1 else 2))
        step = 10.0 ** -spin.decimals()
        spin.setRange(max(lo / k, step), hi / k)
        spin.setSuffix(" " + sym + POWER_MARK[power])
        spin.setValue(v / k)
    finally:
        spin.blockSignals(False)
    return spin


def mm_of(spin):
    """A spin box's value in mm (mm^2, mm^3), whatever unit it shows (unit_spin)."""
    k = spin.property("swmm")
    return spin.value() * (float(k) if k else 1.0)


class FaceColours:
    """Per-face colours on an object's view, put back as they were on restore()."""

    def __init__(self):
        self.saved = {}

    @staticmethod
    def _view(obj):
        """The view that draws the faces: a PartDesign body shows its tip feature's shape."""
        tip = getattr(obj, "Tip", None) if obj.isDerivedFrom("PartDesign::Body") else None
        return (tip or obj).ViewObject

    def paint(self, obj, colours):
        vo = self._view(obj)
        if obj not in self.saved:
            # FreeCAD 1.1 keeps per-face colours in ShapeAppearance (no DiffuseColor on a body's
            # view): save and restore the materials, paint a copy of the first with each colour.
            self.saved[obj] = list(vo.ShapeAppearance)
        base = vo.ShapeAppearance[0] if vo.ShapeAppearance else App.Material()
        materials = []
        for c in colours:
            m = App.Material()
            for name in ("AmbientColor", "SpecularColor", "EmissiveColor", "Shininess", "Transparency"):
                try:
                    setattr(m, name, getattr(base, name))
                except Exception as _fw_err:
                    _fw_log("evaluate.py:130", _fw_err)
            m.DiffuseColor = tuple(float(x) for x in c[:3]) + (1.0,)
            materials.append(m)
        vo.ShapeAppearance = materials

    def restore(self):
        for obj, materials in self.saved.items():
            try:
                self._view(obj).ShapeAppearance = materials
            except Exception as _fw_err:
                _fw_log("evaluate.py:140", _fw_err)
        self.saved = {}


class Overlay:
    """Shapes drawn in the 3D view only (interference volumes), not in the document."""

    def __init__(self):
        self.nodes = []

    def add(self, shape, rgb=(1.0, 0.0, 0.0), transparency=0.3):
        from pivy import coin
        view = Gui.ActiveDocument.ActiveView if Gui.ActiveDocument else None
        if view is None or shape.isNull():
            return
        sep = coin.SoSeparator()
        mat = coin.SoMaterial()
        mat.diffuseColor.setValue(*rgb)
        mat.emissiveColor.setValue(rgb[0] * 0.4, rgb[1] * 0.4, rgb[2] * 0.4)
        mat.transparency.setValue(transparency)
        sep.addChild(mat)
        inp = coin.SoInput()
        inp.setBuffer(shape.writeInventor())
        node = coin.SoDB.readAll(inp)
        if node is None:
            return
        sep.addChild(node)
        view.getSceneGraph().addChild(sep)
        self.nodes.append((view, sep))

    def clear(self):
        for view, sep in self.nodes:
            try:
                view.getSceneGraph().removeChild(sep)
            except Exception as _fw_err:
                _fw_log("evaluate.py:175", _fw_err)
        self.nodes = []


class ReportWindow(QtWidgets.QDialog):
    """Title row of options, a results table or text, and Recalculate / Copy / Close."""

    def __init__(self, title, columns=None, parent=None):
        super().__init__(parent or Gui.getMainWindow())
        self.setWindowTitle(title)
        self.setObjectName("SWEvaluate_" + title.replace(" ", ""))
        self.setFont(ui_font())
        self.resize(560, 480)
        self.layout_ = QtWidgets.QVBoxLayout(self)
        self.options = QtWidgets.QHBoxLayout()
        self.layout_.addLayout(self.options)
        if columns:
            self.table = QtWidgets.QTreeWidget()
            self.table.setHeaderLabels(columns)
            self.table.setRootIsDecorated(False)
            self.table.setAlternatingRowColors(True)
            self.table.itemSelectionChanged.connect(self._picked)
            self.layout_.addWidget(self.table, 1)
            self.text = None
        else:
            self.table = None
            self.text = QtWidgets.QPlainTextEdit()
            self.text.setReadOnly(True)
            self.text.setLineWrapMode(QtWidgets.QPlainTextEdit.NoWrap)
            self.text.setTabStopDistance(36)
            self.layout_.addWidget(self.text, 1)
        self.summary = QtWidgets.QLabel("")
        self.summary.setWordWrap(True)
        self.layout_.addWidget(self.summary)
        row = QtWidgets.QHBoxLayout()
        self.recalc = QtWidgets.QPushButton("Recalculate")
        self.recalc.clicked.connect(self.refresh)
        self.copy = QtWidgets.QPushButton("Copy to Clipboard")
        self.copy.clicked.connect(self._copy)
        close = QtWidgets.QPushButton("Close")
        close.clicked.connect(self.close)
        row.addWidget(self.recalc)
        row.addWidget(self.copy)
        row.addStretch(1)
        row.addWidget(close)
        self.layout_.addLayout(row)
        self.rows = []      # per table row: list of (doc name, object name, sub name) to select

    def set_rows(self, rows):
        self.table.clear()
        self.rows = []
        for cells, picks in rows:
            self.table.addTopLevelItem(QtWidgets.QTreeWidgetItem([str(c) for c in cells]))
            self.rows.append(picks)
        for i in range(self.table.columnCount()):
            self.table.resizeColumnToContents(i)

    def _picked(self):
        items = self.table.selectedItems()
        if not items:
            return
        i = self.table.indexOfTopLevelItem(items[0])
        if i < 0 or i >= len(self.rows):
            return
        Gui.Selection.clearSelection()
        self.row_picking = True         # a result row shows its items: not a pick for the PM's boxes
        try:
            for doc, obj, sub in self.rows[i]:
                try:
                    Gui.Selection.addSelection(doc, obj, sub)
                except Exception as _fw_err:
                    _fw_log("evaluate.py:244", _fw_err)
        finally:
            self.row_picking = False

    def _copy(self):
        if self.text is not None:
            data = self.text.toPlainText()
        else:
            head = [self.table.headerItem().text(i) for i in range(self.table.columnCount())]
            lines = ["\t".join(head)]
            for i in range(self.table.topLevelItemCount()):
                it = self.table.topLevelItem(i)
                lines.append("\t".join(it.text(j) for j in range(self.table.columnCount())))
            data = "\n".join(lines + ["", self.summary.text()])
        QtWidgets.QApplication.clipboard().setText(data)

    def refresh(self):
        try:
            self.compute()
        except Exception as error:
            self.summary.setText("Could not compute: %s" % error)

    def compute(self):
        pass

    def cleanup(self):
        pass

    def closeEvent(self, event):
        self.cleanup()
        _OPEN.pop(type(self).__name__, None)
        super().closeEvent(event)


_OPEN = {}


def _show(cls):
    win = _OPEN.get(cls.__name__)
    if win is None or not win.isVisible():
        win = cls()
        _OPEN[cls.__name__] = win
    win.refresh()
    win.show()
    win.raise_()
    win.activateWindow()
    return win


# ------------------------------------------------------------------ Section Properties
def section_picks():
    """[(label, face, sketch placement or None)] of the picks: planar faces, and the faces a picked
    sketch's closed contours make (with the sketch, for its origin and axes)."""
    out = []
    from . import measure
    for sel in Gui.Selection.getSelectionEx("", 0):     # with the whole path: a sketch counts where it is shown,
        for sub in sel.SubElementNames or ("",):        # also in a moved body or in an assembly's component
            if sub and not sub.endswith("."):
                continue
            held = measure._held(sel.Object, sub)
            if held is None or not held[0].isDerivedFrom("Sketcher::SketchObject"):
                continue
            try:
                import Part
                shape = held[0].Shape.copy()
                shape.Placement = place = App.Placement(held[1])
                wires = [w for w in shape.Wires if w.isClosed()]
                if wires:
                    out.append((held[0].Label, Part.makeFace(wires, "Part::FaceMakerBullseye"), place))
            except Exception as error:
                App.Console.PrintLog("Section Properties: %s: %s\n" % (held[0].Label, error))
    for sel in Gui.Selection.getSelectionEx("", 0):     # with the whole path: a component's face counts where it sits
        for sub, shp in zip(sel.SubElementNames, sel.SubObjects):
            face = sub.split(".")[-1]
            if face.startswith("Face") and shp.Surface.__class__.__name__ == "Plane":
                out.append(("%s of %s" % (face, sel.Object.getSubObject(sub, 1).Label), shp, None))
    return out


def section_faces():
    """Picked planar faces, or the faces made by picked sketches' closed wires."""
    return [f for _l, f, _p in section_picks()]


def section_data(faces):
    """Area, centroid, area moments about the centroid (OCC's sign: products negative) and the
    principal moments and axes of coplanar faces; None without faces."""
    if not faces:
        return None
    n0 = faces[0].normalAt(0, 0)
    faces = [f for f in faces if abs(abs(f.normalAt(0, 0).dot(n0)) - 1.0) < 1e-6]
    # Area and centroid each integrate the face. Use the same
    # measurements for the centroid and all nine tensor components.
    from . import exactmass
    measured = [(f, f.Area, f.CenterOfMass) for f in map(exactmass.flat, faces)]
    area = sum(a for _, a, _ in measured)
    if area <= 0.:
        return None
    c = App.Vector()
    for _, a, center in measured:
        c += center * a
    c = c * (1.0 / area)
    m = [[0.0] * 3 for _ in range(3)]
    for f, a, center in measured:
        mi = f.MatrixOfInertia
        d = center - c
        dv = (d.x, d.y, d.z)
        for i in range(3):
            for j in range(3):
                shift = a * ((dv[0] ** 2 + dv[1] ** 2 + dv[2] ** 2) * (i == j) - dv[i] * dv[j])
                m[i][j] += mi.A[i * 4 + j] + shift
    return {"faces": faces, "area": area, "center": c, "m": m, "normal": n0, "principal": _jacobi(m)}


def _rotated(m, rot):
    """Tensor m (world axes) in the axes of rotation rot: R^T M R."""
    r = rot.toMatrix()
    R = [[r.A[i * 4 + j] for j in range(3)] for i in range(3)]
    return [[sum(R[k][i] * m[k][l] * R[l][j] for k in range(3) for l in range(3)) for j in range(3)] for i in range(3)]


def section_report(faces, frame=None, frame_label=None, sketch=None):
    return _section_report(section_data(faces), frame, frame_label, sketch)


def _section_report(d, frame, frame_label, sketch, settings=None):
    if d is None:
        return "Select planar faces or a sketch with closed contours, then press Recalculate."
    faces, area, c, m, n0 = d["faces"], d["area"], d["center"], d["m"], d["normal"]
    # the report's units: the document's, or Options... > Use custom settings (inches in IPS, as SolidWorks)
    from . import massprops
    places, scientific, negative, _, system, _ = settings or massprops.report_settings()
    _, k, unit = system[:3]

    def number(value):
        return massprops._fmt(value, places, scientific)

    k2, k4 = k ** 2, k ** 4
    frame = frame or App.Placement()
    local = frame.inverse().multVec(c)
    mf = _rotated(m, frame.Rotation)
    where = "output coordinate system" if frame_label is None else frame_label
    lines = ["Section properties of %d selected face%s" % (len(faces), "" if len(faces) == 1 else "s"), "",
             "Area = %s square %s" % (number(area / k2), unit), "",
             "Centroid relative to %s origin: ( %s )" % (where, unit)]
    for axis, value in zip("XYZ", (local.x, local.y, local.z)):
        lines.append("\t%s = %s" % (axis, number(value / k)))
    if sketch is not None:
        s = sketch.inverse().multVec(c)
        lines += ["", "Centroid relative to sketch origin: ( %s )" % unit,
                  "\tX = %s" % number(s.x / k), "\tY = %s" % number(s.y / k)]
    lines += ["", "Moments of area, at the centroid, aligned with the output coordinate system: ( %s ^ 4 )" % unit]
    names = "xyz"
    for i in range(3):
        lines.append("\t" + "\t".join("L%s%s = %s" % (names[i], names[j], number((mf[i][j] if i == j or negative else -mf[i][j]) / k4))
                                      for j in range(3)))
    lines += ["", "Polar moment of area, at the centroid = %s %s ^ 4" % (number(_polar(m, n0) / k4), unit)]
    principal = d["principal"]
    if sketch is not None:
        sx = sketch.Rotation.multVec(App.Vector(1, 0, 0))
        # the in-plane principal axis of the smaller moment (Ix), against the sketch's X axis
        flat = [p for p in principal if abs(App.Vector(*p[1]).dot(n0)) < 0.5] or principal
        ax = App.Vector(*min(flat, key=lambda p: p[0])[1])
        ax = ax - n0 * ax.dot(n0)
        if ax.Length > 1e-9:
            ang = math.degrees(math.atan2(n0.dot(sx.cross(ax)), sx.dot(ax)))
            while ang > 90:
                ang -= 180
            while ang <= -90:
                ang += 180
            lines += ["", "Angle between principal axes and sketch axes = %s degrees" % number(ang)]
    lines += ["", "Principal axes of area and principal moments of area, at the centroid: ( %s ^ 4 )" % unit]
    for name, (moment, axis) in zip(("Ix", "Iy", "Iz"), principal):
        a = frame.Rotation.inverted().multVec(App.Vector(*axis))
        lines.append("\t %s = (%s, %s, %s)   \tP%s = %s" % (name, _f(a.x, 3), _f(a.y, 3), _f(a.z, 3), name[1], number(moment / k4)))
    # parallel axis: moments about the output coordinate system's origin, along its axes
    dvec = c - frame.Base
    dv = (dvec.x, dvec.y, dvec.z)
    mo = [[m[i][j] + area * ((dv[0] ** 2 + dv[1] ** 2 + dv[2] ** 2) * (i == j) - dv[i] * dv[j]) for j in range(3)]
          for i in range(3)]
    mo = _rotated(mo, frame.Rotation)
    lines += ["", "Moments of area, at the output coordinate system: ( %s ^ 4 )" % unit]
    for i in range(3):
        lines.append("\t" + "\t".join("I%s%s = %s" % (names[i], names[j], number((mo[i][j] if i == j or negative else -mo[i][j]) / k4))
                                      for j in range(3)))
    return "\n".join(lines)


def _polar(m, n):
    """Polar moment about the face normal through the centroid: n . M . n."""
    v = (n.x, n.y, n.z)
    return sum(v[i] * m[i][j] * v[j] for i in range(3) for j in range(3))


class SectionPropertiesWindow(ReportWindow):
    """SolidWorks: Tools > Evaluate > Section Properties: Options..., Recalculate, the Selected
    items box (follows the picks), Report coordinate values relative to, the report, Show output
    coordinate system in corner of window, Print..., Copy to Clipboard, Close. The principal axes
    are drawn at the centroid as SolidWorks does."""

    def __init__(self):
        super().__init__("Section Properties")
        from . import massprops
        self.massprops = massprops
        from . import pmlength
        self._report_doc = self._report_units = None
        pmlength.watch_view_editor(self)
        self.options_button = QtWidgets.QPushButton("Options...")
        self.options_button.setObjectName("SWSectionOptions")
        self.options_button.clicked.connect(self._options)
        self.options.addWidget(self.options_button)
        self.options.addStretch(1)
        at = 1
        self.items = QtWidgets.QListWidget()
        self.items.setObjectName("SWSectionSelected")
        self.items.setMaximumHeight(64)
        self.layout_.insertWidget(at, QtWidgets.QLabel("Selected items:"))
        self.layout_.insertWidget(at + 1, self.items)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Report coordinate values relative to:"))
        self.frame = QtWidgets.QComboBox()
        self.frame.setObjectName("SWSectionFrame")
        self.frame.activated.connect(lambda *a: self.refresh())
        row.addWidget(self.frame, 1)
        self.layout_.insertLayout(at + 2, row)
        self.axis = QtWidgets.QCheckBox("Show output coordinate system in corner of window")
        self.axis.setObjectName("SWSectionShowAxis")
        self.axis.setChecked(True)
        self.axis.toggled.connect(self._axis)
        self.layout_.insertWidget(self.layout_.count() - 1, self.axis)
        self.print_button = QtWidgets.QPushButton("Print...")
        self.print_button.setObjectName("SWSectionPrint")
        self.print_button.clicked.connect(self._print)
        self.layout_.itemAt(self.layout_.count() - 1).layout().insertWidget(1, self.print_button)
        self.triad = massprops.Triad()
        self._axis_before = None
        self._sel_timer = QtCore.QTimer(self)
        self._sel_timer.setSingleShot(True)
        self._sel_timer.setInterval(150)
        from . import safetimer
        self._sel_timer.timeout.connect(safetimer.calm(lambda: self.isVisible() and self.refresh()))
        self._observer = massprops._SelWatch(self._sel_timer)
        Gui.Selection.addObserver(self._observer)

    def _frames(self):
        doc = App.ActiveDocument
        items = [("-- default --", None)] + self.massprops.frames(doc)
        now = self.frame.currentText()
        self.frame.blockSignals(True)
        self.frame.clear()
        for label, _p in items:
            self.frame.addItem(label)
        index = self.frame.findText(now)
        self.frame.setCurrentIndex(index if index >= 0 else 0)
        self.frame.blockSignals(False)
        return dict(items)

    _refresh_without_document = True

    def _refresh_document_units(self, active=None, display=None, precision=None):
        if self._report_doc is not active or self._report_units != self.massprops.report_settings():
            self.refresh()

    def compute(self):
        self._sel_timer.stop()
        self._report_doc = App.ActiveDocument
        self._report_units = self.massprops.report_settings()
        picks = section_picks() if self._report_doc is not None else []
        self.items.clear()
        for label, _f_, _p in picks:
            self.items.addItem(label)
        places = self._frames()
        label = self.frame.currentText()
        frame = places.get(label)
        sketch = next((p for _l, _fc, p in picks if p is not None), None)
        faces = [fc for _l, fc, _p in picks]
        d = section_data(faces)
        text = _section_report(d, frame, None if frame is None else label, sketch, self._report_units)
        self.massprops.set_report_text(self.text, text)
        if d is None:
            self.triad.hide()
            return
        self.triad.show({"center": tuple(d["center"]), "principal": d["principal"], "shapes": d["faces"],
                         "volume": d["area"] ** 1.5})
        self._axis(self.axis.isChecked())

    def _options(self):
        if self.massprops.OptionsBox(self, axis=False).exec_():      # massprops-1119: its own corner-axis box stays on this dialog
            self.refresh()

    def _print(self):
        """Print... the report; without Qt's print support, a PDF of it opens instead."""
        from PySide import QtGui as G
        doc = G.QTextDocument(self.text.toPlainText())
        try:
            try:
                from PySide import QtPrintSupport
            except ImportError:
                from PySide6 import QtPrintSupport
            printer = QtPrintSupport.QPrinter()
            if QtPrintSupport.QPrintDialog(printer, self).exec_():
                (doc.print_ if hasattr(doc, "print_") else doc.print)(printer)
        except Exception:
            import os
            import tempfile
            path = os.path.join(tempfile.gettempdir(), "Section-Properties.pdf")
            try:
                open(path, "ab").close()        # pkg321: still open (locked) in a PDF viewer: a new name
            except OSError:
                path = os.path.join(tempfile.gettempdir(), "Section-Properties-%d.pdf" % int(time.time() * 1000))
            writer = G.QPdfWriter(path)
            (doc.print_ if hasattr(doc, "print_") else doc.print)(writer)
            del writer
            G.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(path))
            self.pdf = path

    def _axis(self, on):
        """The view's corner coordinate system, on while the box asks for it (put back on close)."""
        try:
            view = Gui.ActiveDocument.ActiveView
        except Exception:
            return
        if not hasattr(view, "setAxisCross"):
            return
        if self._axis_before is None:
            try:
                self._axis_before = (view, bool(view.hasAxisCross()))
            except Exception:
                self._axis_before = (view, False)
        try:
            view.setAxisCross(bool(on))
        except Exception as _fw_err:
            _fw_log("evaluate.py:554", _fw_err)

    def cleanup(self):
        self.triad.hide()
        try:
            Gui.Selection.removeObserver(self._observer)
        except Exception as _fw_err:
            _fw_log("evaluate.py:561", _fw_err)
        if self._axis_before is not None:
            view, was = self._axis_before
            try:
                view.setAxisCross(was)
            except Exception as _fw_err:
                _fw_log("evaluate.py:567", _fw_err)
            self._axis_before = None


@command("SWStyle_SectionProperties", "Section Properties",
         "Area, centroid and area moments of the selected planar faces or sketch.")
def section_properties():
    return _show(SectionPropertiesWindow)


# ------------------------------------------------------------------ Interference Detection
def interferences(objs, tol=1e-6):
    from . import commonvolume
    out = []
    shapes = [(o, o.Shape) for o in objs]
    # multibody parts: each solid of one object against the others too
    items = []
    for o, s in shapes:
        sol = list(s.Solids)
        if len(sol) == 1:
            items.append((o.Label, o, sol[0]))
        else:
            for k, so in enumerate(sol):
                items.append(("%s / body %d" % (o.Label, k + 1), o, so))
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            a, b = items[i][2], items[j][2]
            if not a.BoundBox.intersect(b.BoundBox):
                continue
            try:
                common = commonvolume.common(a, b)
            except commonvolume.NotFound as about:
                out.append((items[i], items[j], commonvolume.Unplaced(about.volume)))
                continue
            except Exception as error:
                App.Console.PrintWarning("FreeCAD: Interference Detection: %s and %s: %s\n" % (items[i][0], items[j][0], error))
                continue
            if common is None or common.Volume <= tol:
                continue
            out.append((items[i], items[j], common))
    return out


class InterferenceWindow(ReportWindow):
    """SolidWorks: Tools > Evaluate > Interference Detection (HIDD_DVE_INTERFERENCE.htm),
    multibody part version: Calculate, results with volumes, red highlight."""

    def __init__(self):
        super().__init__("Interference Detection", ["Interference", "Volume (%s)" % unit_name(3)])
        self.recalc.setText("Calculate")
        self.overlay = Overlay()

    def compute(self):
        self.overlay.clear()
        from . import exactmass
        objs = picked_or_visible()
        found = interferences(objs)
        rows = []
        for k, (a, b, common) in enumerate(found):
            self.overlay.add(common)
            doc = a[1].Document.Name
            about = getattr(common, "about", None)
            size = _f(in_doc(exactmass.volume(common) if about is None else about, 3), 4 if doc_unit()[1] > 1 else 2)
            rows.append((("Interference%d: %s, %s" % (k + 1, a[0], b[0]), size if about is None else "about " + size),
                         [(doc, a[1].Name, ""), (doc, b[1].Name, "")]))
        self.set_rows(rows)
        self.summary.setText("%d bodies checked. %s" % (
            len(objs), "No interferences." if not found else "%d interference%s, shown in red." % (len(found), "" if len(found) == 1 else "s")))

    def cleanup(self):
        self.overlay.clear()


@command("SWStyle_InterferenceDetection", "Interference Detection",
         "Finds overlapping volumes between the bodies of the part.")
def interference_detection():
    try:                    # interferencepm-050: SolidWorks' PropertyManager in an assembly (switch on)
        from . import interferencepm
        panel = interferencepm.open_pm()
        if panel is not None:
            return panel
    except Exception as _fw_err:
        _fw_log("evaluate.py:interferencepm", _fw_err)
    return _show(InterferenceWindow)


# ------------------------------------------------------------------ Draft Analysis
POSITIVE, NEGATIVE, REQUIRES, STRADDLE = (0.0, 0.75, 0.0), (0.85, 0.0, 0.0), (1.0, 0.85, 0.0), (0.2, 0.55, 1.0)


def _face_angles(face, pull, n=5):
    """Draft angles (deg) sampled over the face: 90 - angle(normal, pull); positive faces the pull."""
    u0, u1, v0, v1 = face.ParameterRange
    out = []
    for i in range(n):
        for j in range(n):
            u = u0 + (u1 - u0) * (i + 0.5) / n
            v = v0 + (v1 - v0) * (j + 0.5) / n
            try:
                if not face.isInside(face.valueAt(u, v), 1e-6, True):
                    continue
                nrm = face.normalAt(u, v)
            except Exception:
                continue
            cosang = max(-1.0, min(1.0, nrm.dot(pull)))
            out.append(90.0 - math.degrees(math.acos(cosang)))
    if not out:
        try:
            cosang = max(-1.0, min(1.0, face.normalAt(*face.Surface.parameter(face.CenterOfMass)).dot(pull)))
            out.append(90.0 - math.degrees(math.acos(cosang)))
        except Exception:
            out.append(0.0)
    return out


def draft_range(face, pull):
    """(least, most) draft angle on the face, its borders and corners too: a round that runs out into an upright wall has 0 degrees
    there, which no point inside it has."""
    kind = face.Surface.__class__.__name__
    if kind == "Plane":
        only = _face_angles(face, pull, 1) if face.isPartOfDomain(*_middle(face)) else _face_angles(face, pull)
        return min(only), max(only)

    def angle(u, v):
        try:
            n = face.normalAt(u, v)
        except Exception:           # the tip of a cone has none
            return None
        return 90.0 - math.degrees(math.acos(max(-1.0, min(1.0, n.dot(pull))))) if n.Length > 0.5 else None

    def climb(sign, best, moves, step, value, there=lambda *at: True):
        """From a point with the angle best to the end of the rise there: the steps get half as long each time none of them helps."""
        a, at = best
        for _k in range(60):
            for move in moves:
                to = tuple(x + d * step for x, d in zip(at, move))
                b = value(*to)
                if b is not None and sign * b > sign * a + 1e-6 and there(*to):     # (this question takes the time)
                    a, at = b, to
                    break
            else:
                step /= 2.0
                if step < 1e-5:
                    break
        return a
    much, few = (7, 2) if kind in ("Cylinder", "Cone", "Sphere", "Toroid") else (13, 4)     # those have no hidden waves
    u0, u1, v0, v1 = face.ParameterRange
    du, dv = u1 - u0, v1 - v0
    inside, found = [], []
    for i in range(much):
        for j in range(much):
            at = u0 + du * (i + 0.5) / much, v0 + dv * (j + 0.5) / much
            a = angle(*at) if face.isPartOfDomain(*at) else None
            if a is not None:
                inside.append((a, at))
    ways = ((du, 0), (-du, 0), (0, dv), (0, -dv), (du, dv), (-du, -dv), (du, -dv), (-du, dv))
    for sign in (-1.0, 1.0):                # between the points it can go a little further: from the best few of them
        inside.sort(key=lambda got: -sign * got[0])
        for best in inside[:few]:
            found.append(climb(sign, best, ways, 0.5 / much, angle, face.isPartOfDomain))
    for edge in face.Edges:
        try:
            curve, first, last = face.curveOnSurface(edge)
        except Exception:                   # (an edge without its curve on the face)
            continue

        def along(t):
            if not 0.0 <= t <= 1.0:
                return None
            at = curve.value(first + (last - first) * t)
            return angle(at.x, at.y)
        row = [(a, (t,)) for a, t in ((along(k / 12.0), k / 12.0) for k in range(13)) if a is not None]
        if row:
            found += [climb(-1.0, min(row), ((1,), (-1,)), 1 / 24.0, along), climb(1.0, max(row), ((1,), (-1,)), 1 / 24.0, along)]
    if not found:
        found = _face_angles(face, pull)
    return min(found), max(found)


def _middle(face):
    u0, u1, v0, v1 = face.ParameterRange
    return (u0 + u1) / 2.0, (v0 + v1) / 2.0


def classify_draft(face, pull, angle):
    a = _face_angles(face, pull)
    if min(a) >= angle - 1e-6:
        return "positive"
    if max(a) <= -angle + 1e-6:
        return "negative"
    if max(a) < angle and min(a) > -angle:
        return "requires"
    return "straddle"


COLOURS = {"positive": POSITIVE, "negative": NEGATIVE, "requires": REQUIRES, "straddle": STRADDLE}
LABELS = {"positive": "Positive draft", "negative": "Negative draft", "requires": "Requires draft", "straddle": "Straddle faces"}


def picked_shapes():
    """[(name, shape or None, object, placement)] of what is picked, where the view shows it: with the turn of the body, of the
    Part containers and of the components it is in."""
    from .measure import _above, _held
    out = []
    for sel in Gui.Selection.getSelectionEx("", 0):
        for sub in sel.SubElementNames or [""]:
            held = _held(sel.Object, sub)
            if held is None:
                continue
            element = sub.rsplit(".", 1)[-1]
            shape = None
            if element:
                try:
                    shape = sel.Object.getSubObject(sub).copy()
                    shape.Placement = _above(sel.Object).multiply(shape.Placement)
                except Exception:       # (nothing there any more)
                    continue
            out.append((held[0].Label + ("." + element if element else ""), shape, held[0], App.Placement(held[1])))
    return out


def _pull_from_selection():
    """(direction in the model, name) of the picked flat face, straight edge, plane or axis, or (None, None)."""
    for name, shape, obj, place in picked_shapes():
        try:
            if shape is not None and shape.ShapeType == "Face" and shape.Surface.__class__.__name__ == "Plane":
                return shape.normalAt(0, 0), name
            if shape is not None and shape.ShapeType == "Edge" and shape.Curve.__class__.__name__ in ("Line", "LineSegment"):
                d = shape.Vertexes[-1].Point - shape.Vertexes[0].Point
                return d.normalize(), name
        except Exception:
            continue
        if shape is None:
            if obj.isDerivedFrom("App::Plane") or obj.isDerivedFrom("PartDesign::Plane") or obj.isDerivedFrom("PartDesign::Line"):
                return place.Rotation.multVec(App.Vector(0, 0, 1)), name
            if obj.isDerivedFrom("App::Line"):          # an origin's axis lies along its own X
                return place.Rotation.multVec(App.Vector(1, 0, 0)), name
    return None, None


class DraftAnalysisWindow(ReportWindow):
    """SolidWorks: View > Display > Draft Analysis (HIDD_DVE_DRAFT_ANALYSIS_features.htm):
    Direction of Pull, Draft Angle, face classification colours with counts."""

    def __init__(self):
        super().__init__("Draft Analysis", ["Face classification", "Faces"])
        self.recalc.setText("Calculate")
        self.colours = FaceColours()
        self.options.addWidget(QtWidgets.QLabel("Direction of pull:"))
        self.direction = QtWidgets.QLabel("Z axis")
        self.options.addWidget(self.direction)
        self.reverse = QtWidgets.QCheckBox("Reverse")
        self.options.addWidget(self.reverse)
        self.options.addWidget(QtWidgets.QLabel("Draft angle:"))
        self.angle = QtWidgets.QDoubleSpinBox()
        self.angle.setRange(0.0, 89.0)
        self.angle.setValue(1.0)
        self.angle.setSuffix(" °")
        self.options.addWidget(self.angle)
        self.options.addStretch(1)
        self.pull = App.Vector(0, 0, 1)
        self.reverse.toggled.connect(self.refresh)
        self.angle.valueChanged.connect(self.refresh)
        self.counts = {}

    def compute(self):
        pull, name = _pull_from_selection()
        if pull is not None:
            self.pull, self.direction_name = pull, name
            self.direction.setText(name)
        pull = self.pull * (-1.0 if self.reverse.isChecked() else 1.0)
        self.colours.restore()
        counts = dict.fromkeys(COLOURS, 0)
        for obj in visible_bodies():
            kinds = [classify_draft(f, pull, self.angle.value()) for f in in_place(obj).Shape.Faces]
            for k in kinds:
                counts[k] += 1
            self.colours.paint(obj, [COLOURS[k] for k in kinds])
        self.counts = counts
        self.set_rows([((LABELS[k], counts[k]), []) for k in ("positive", "requires", "negative", "straddle")])
        self.summary.setText("Green faces have at least the draft angle towards the pull, red away from it, "
                             "yellow need draft, blue faces straddle. Pick a planar face or a straight edge, "
                             "then Calculate, to set the direction of pull.")

    def cleanup(self):
        self.colours.restore()


@command("SWStyle_DraftAnalysis", "Draft Analysis",
         "Colors faces by their draft against a direction of pull.")
def draft_analysis():
    return _show(DraftAnalysisWindow)


# ------------------------------------------------------------------ Geometry Analysis
def _normals(face, edge):
    """The face's outward direction at a point of the edge, as a function. Face.normalAt takes a millisecond on a large spline
    face: it is asked once, for the side."""
    surface = face.Surface
    for share in (0.5, 0.3, 0.7):
        middle = surface.parameter(edge.valueAt(edge.FirstParameter + (edge.LastParameter - edge.FirstParameter) * share))
        try:
            side = 1.0 if surface.normal(*middle).dot(face.normalAt(*middle)) > 0 else -1.0
            break
        except Exception:           # (no direction there: the point of a cone, a corner drawn to nothing)
            continue
    else:
        raise ValueError("no direction")
    return lambda p: surface.normal(*surface.parameter(p)) * side


def geometry_problems(objs, edge_len=0.1, face_angle=10.0):
    """Short edges, small faces, sliver faces, knife edges (SolidWorks' Geometry Analysis options)."""
    found = []
    for obj in objs:
        shape = obj.Shape
        doc = obj.Document.Name
        for i, e in enumerate(shape.Edges):
            if e.Length < edge_len:
                found.append(("Short edge", "Edge%d" % (i + 1), len_text(e.Length, 1, 4), (doc, obj.Name, "Edge%d" % (i + 1)), obj))
        for i, f in enumerate(shape.Faces):
            if f.Area < edge_len ** 2:
                found.append(("Small face", "Face%d" % (i + 1), len_text(f.Area, 2, 4), (doc, obj.Name, "Face%d" % (i + 1)), obj))
            else:
                w = edge_len
                p = sum(e.Length for e in f.Edges)
                if f.Area < w * (p / 2.0 - w):
                    found.append(("Sliver face", "Face%d" % (i + 1), len_text(f.Area, 2, 4), (doc, obj.Name, "Face%d" % (i + 1)), obj))
        # knife edges: the two faces meet at a sharp angle (inside angle below face_angle)
        for i, e in enumerate(shape.Edges):
            faces = shape.ancestorsOfType(e, __import__("Part").Face)
            if len(faces) != 2:
                continue
            between = 180.0
            try:
                normals = [_normals(face, e) for face in faces]
            except Exception:
                continue
            for share in (0.02, 0.25, 0.5, 0.75, 0.98):         # (it can change along the edge)
                try:
                    p = e.valueAt(e.FirstParameter + (e.LastParameter - e.FirstParameter) * share)
                    n1, n2 = [normal(p) for normal in normals]
                except Exception:
                    continue
                between = min(between, 180.0 - math.degrees(math.acos(max(-1.0, min(1.0, n1.dot(n2))))))
            if between < face_angle:
                found.append(("Knife edge", "Edge%d" % (i + 1), _f(between, 2) + " °", (doc, obj.Name, "Edge%d" % (i + 1)), obj))
    return found


class GeometryAnalysisWindow(ReportWindow):
    """SolidWorks: Tools > Geometry Analysis (t_running_geometry_analysis.htm)."""

    def __init__(self):
        super().__init__("Geometry Analysis", ["Problem", "Body", "Entity", "Value"])
        self.recalc.setText("Calculate")
        self.options.addWidget(QtWidgets.QLabel("Edge length below:"))
        self.length = QtWidgets.QDoubleSpinBox()
        self.length.setDecimals(3)
        self.length.setRange(0.001, 1000.0)
        self.length.setValue(0.1)
        self.length.setSuffix(" mm")
        self.options.addWidget(self.length)
        self.options.addWidget(QtWidgets.QLabel("Face angle below:"))
        self.angle = QtWidgets.QDoubleSpinBox()
        self.angle.setRange(0.1, 90.0)
        self.angle.setValue(10.0)
        self.angle.setSuffix(" °")
        self.options.addWidget(self.angle)
        self.options.addStretch(1)

    def compute(self):
        objs = picked_or_visible()
        found = geometry_problems(objs, self.length.value(), self.angle.value())
        self.set_rows([((kind, obj.Label, ent, val), [pick]) for kind, ent, val, pick, obj in found])
        self.summary.setText("%d bodies analyzed. %s" % (len(objs), "No problem geometry found." if not found
                                                         else "%d item%s found; click one to select it." % (len(found), "" if len(found) == 1 else "s")))


@command("SWStyle_GeometryAnalysis", "Geometry Analysis",
         "Finds short edges, small and sliver faces and knife edges.")
def geometry_analysis():
    return _show(GeometryAnalysisWindow)


# ------------------------------------------------------------------ Performance Evaluation
def is_feature(obj):
    """A row of SolidWorks' feature list: a body's features and sketches, or a loose solid or
    surface feature; not the tree's folders, bodies, notes, markups or comments."""
    if obj.isDerivedFrom("App::DocumentObjectGroup") or obj.TypeId in ("PartDesign::Body", "App::Annotation",
                                                                        "Spreadsheet::Sheet", "App::Part"):
        return False
    if getattr(getattr(obj, "Proxy", None), "Type", None) in ("FreeWorksComment", "FreeWorksComments", "FreeWorksMarkups"):
        return False
    if type(getattr(obj, "Proxy", None)).__name__ == "MarkupObject":
        return False
    if any(p.isDerivedFrom("PartDesign::Body") and obj in p.Group for p in obj.InList):
        return True
    return obj.isDerivedFrom("Part::Feature") and not obj.isDerivedFrom("PartDesign::Feature") \
        and not (obj.Label or "").startswith(("Material", "Solid Bodies", "Surface Bodies"))


def tree_order(obj):
    """Where the feature sits in the FeatureManager tree: its body's place, then its place in the body."""
    doc = obj.Document
    names = [o.Name for o in doc.Objects]
    for p in obj.InList:
        if p.isDerivedFrom("PartDesign::Body") and obj in p.Group:
            return (names.index(p.Name), p.Group.index(obj))
    return (names.index(obj.Name) if obj.Name in names else 0, 0)


def feature_times(doc):
    """Recompute each feature on its own, in tree order, and time it."""
    # the times are real builds: the slow-feature result cache (fcache) is not used here
    try:
        from . import fcache
        fcache.BYPASS[0] = True
    except Exception:
        fcache = None
    try:
        return _feature_times(doc)
    finally:
        if fcache is not None:
            fcache.BYPASS[0] = False


def _feature_times(doc):
    out = []
    order = doc.TopologicalSortedObjects if hasattr(doc, "TopologicalSortedObjects") else doc.Objects
    for obj in order:
        if obj.TypeId in ("App::Origin", "App::Line", "App::Plane", "App::Point") or obj.isDerivedFrom("App::OriginFeature"):
            continue
        if not hasattr(obj, "recompute") or not is_feature(obj):
            continue
        obj.touch()
        t0 = time.perf_counter()
        try:
            obj.recompute()
        except Exception as _fw_err:
            _fw_log("evaluate.py:878", _fw_err)
        out.append((obj, time.perf_counter() - t0))
    doc.recompute()
    return out


OPEN_TIMES = {}         # document name -> seconds it took to open (Open Performance)


class _OpenWatch:
    """Times each document's opening: from its creation to the first idle moment after (a new,
    unsaved document has no file and is not counted)."""

    def slotCreatedDocument(self, doc):
        name, t0 = doc.Name, time.perf_counter()

        def done():
            d = App.listDocuments().get(name)
            if d is not None and d.FileName:
                OPEN_TIMES[name] = time.perf_counter() - t0
        QtCore.QTimer.singleShot(0, done)


_open_watch = None


def watch_open_times():
    global _open_watch
    if _open_watch is None:
        _open_watch = _OpenWatch()
        App.addDocumentObserver(_open_watch)
    return _open_watch


def triangles(bodies, deviation=None):
    """The graphics triangles the bodies need at the part's image quality (Graphics Performance)."""
    n = 0
    for b in bodies:
        try:
            dev = deviation if deviation is not None else 0.5
            box = b.Shape.BoundBox
            tol = max(1e-3, (box.XLength + box.YLength + box.ZLength) / 300.0 * dev)
            n += len(b.Shape.tessellate(tol)[1])
        except Exception:
            continue
    return n


def _key(face):
    c = face.CenterOfMass
    return (type(face.Surface).__name__, round(face.Area, 4), round(c.x, 4), round(c.y, 4), round(c.z, 4))


def feature_graphics(obj, deviation=None):
    """(faces, graphics triangles) a feature adds to the part (SolidWorks 2025's Performance Evaluation
    columns): the faces of its result that its base did not have, tessellated at the part's quality."""
    try:
        shape = obj.Shape
        if shape.isNull() or not shape.Faces:
            return 0, 0
    except Exception:
        return 0, 0
    base = getattr(obj, "BaseFeature", None)
    old = set()
    try:
        if base is not None and not base.Shape.isNull():
            old = {_key(f) for f in base.Shape.Faces}
    except Exception:
        old = set()
    new = [f for f in shape.Faces if _key(f) not in old]
    if obj.isDerivedFrom("Sketcher::SketchObject"):
        return 0, 0
    dev = deviation if deviation is not None else 0.5
    box = shape.BoundBox
    tol = max(1e-3, (box.XLength + box.YLength + box.ZLength) / 300.0 * dev)
    n = 0
    for f in new:
        try:
            n += len(f.tessellate(tol)[1])
        except Exception:
            continue
    return len(new), n


def performance_sections(doc, times):
    """SolidWorks' Performance Evaluation sections: [(section, [(row, value)])]."""
    total = sum(t for _, t in times)
    bodies = visible_bodies(doc)
    solids = sum(len(b.Shape.Solids) for b in bodies)
    surfaces = 0
    for o in doc.Objects:
        sh = getattr(o, "Shape", None)
        try:
            if sh is None or sh.isNull() or not sh.Faces or sh.Solids or not is_feature(o) \
                    or getattr(o, "SWStyleKind", "") == "CosmeticThread" or o.isDerivedFrom("Sketcher::SketchObject"):
                continue
            if any(p.isDerivedFrom("PartDesign::Body") for p in o.InList) or o.ViewObject is None \
                    or not o.ViewObject.Visibility:
                continue
            if any(o in getattr(x, "OutList", []) and getattr(x, "Shape", None) is not None for x in o.InList
                   if x.isDerivedFrom("Part::Feature")):
                continue        # used by a later feature
            surfaces += len(sh.Shells) or 1
        except Exception as _fw_err:
            _fw_log("evaluate.py:982", _fw_err)
    faces = sum(len(b.Shape.Faces) for b in bodies)
    edges = sum(len(b.Shape.Edges) for b in bodies)
    sketches = sum(1 for o, _t in times if o.isDerivedFrom("Sketcher::SketchObject"))
    imported = sum(1 for o, _t in times if o.TypeId == "Part::Feature")
    try:
        from . import equations
        n_eq = len(equations.equations(doc)) + len(equations.variables(doc))
    except Exception:
        n_eq = 0
    try:
        from . import configmanager
        t = configmanager.table(doc)
        n_cfg = len(t.names()) if t is not None else 1
    except Exception:
        n_cfg = 1
    slow = max(times, key=lambda x: x[1]) if times else None
    try:
        dev = App.ParamGet("User parameter:BaseApp/Preferences/Mod/Part").GetFloat("MeshDeviation", 0.5)
    except Exception:
        dev = 0.5
    check = App.ParamGet("User parameter:BaseApp/Preferences/Mod/Part/Boolean").GetBool("CheckModel", True)
    opened = OPEN_TIMES.get(doc.Name)
    return [
        ("Open Performance", [("Time to open the document",
                               (_f(opened, 3) + " s") if opened is not None else "Not opened from a file this session")]),
        ("Rebuild Performance", [("Total rebuild time", _f(total, 3) + " s"),
                                 ("Number of features", str(len(times))),
                                 ("Slowest feature", ("%s (%s s)" % (slow[0].Label, _f(slow[1], 3))) if slow else "-")]),
        ("Graphics Performance", [("Graphics triangles", str(triangles(bodies, dev))),
                                  ("Image quality (deviation)", _f(dev, 2) + " %")]),
        ("Settings Performance", [("Verification on rebuild", "On" if check else "Off")]),
        ("Statistics", [("Solid bodies", str(solids)), ("Surface bodies", str(surfaces)), ("Faces", str(faces)),
                        ("Edges", str(edges)), ("Sketches", str(sketches)), ("Imported features", str(imported)),
                        ("Equations and global variables", str(n_eq)), ("Configurations", str(n_cfg))]),
    ]


class PerformanceWindow(ReportWindow):
    """SolidWorks: Tools > Evaluate > Performance Evaluation (the older Feature Statistics): Open,
    Rebuild, Graphics and Settings Performance and the part's statistics, then every feature's
    rebuild time, slowest first or in feature order (click the column titles), Refresh, Print...,
    Copy to Clipboard."""

    def __init__(self):
        super().__init__("Performance Evaluation", ["Feature", "Time %", "Time (s)", "Faces", "Graphics Triangles"])
        self.graphics = {}          # feature name -> (faces, triangles), SolidWorks 2025's columns
        self.recalc.setText("Refresh")
        self.sections = QtWidgets.QTreeWidget()
        self.sections.setObjectName("SWPerformanceSections")
        self.sections.setHeaderLabels(["Performance", "Value"])
        self.sections.setMaximumHeight(230)
        self.layout_.insertWidget(1, self.sections)
        self.options.addWidget(QtWidgets.QLabel("Features:"))
        self.order = QtWidgets.QComboBox()
        self.order.setObjectName("SWPerformanceSort")
        self.order.addItems(["Slowest first", "Feature order", "Most graphics triangles"])
        self.order.currentIndexChanged.connect(self._show_times)
        self.options.addWidget(self.order)
        self.options.addStretch(1)
        self.table.header().setSectionsClickable(True)
        self.table.header().sectionClicked.connect(
            lambda col: self.order.setCurrentIndex(1 if col == 0 else 2 if col in (3, 4) else 0))
        self.table.setObjectName("SWPerformanceFeatures")
        self.times = []
        # SolidWorks' Feature Statistics / Performance Evaluation: Print as well as Copy
        self.print_button = QtWidgets.QPushButton("Print...")
        self.print_button.setObjectName("SWPerformancePrint")
        self.print_button.clicked.connect(self.print_report)
        self.layout_.itemAt(self.layout_.count() - 1).layout().insertWidget(2, self.print_button)

    def report_text(self):
        lines = [self.windowTitle(), ""]
        for i in range(self.sections.topLevelItemCount()):
            top = self.sections.topLevelItem(i)
            lines.append(top.text(0))
            for j in range(top.childCount()):
                lines.append("  %s\t%s" % (top.child(j).text(0), top.child(j).text(1)))
        lines.append("")
        lines.append("\t".join(self.table.headerItem().text(i) for i in range(self.table.columnCount())))
        for r in range(self.table.topLevelItemCount()):
            item = self.table.topLevelItem(r)
            lines.append("\t".join(item.text(i) for i in range(self.table.columnCount())))
        return "\n".join(lines)

    def _copy(self):
        QtWidgets.QApplication.clipboard().setText(self.report_text())

    def print_report(self, printer=None):
        """Print...: the report on a printer (or a PDF file from the print box)."""
        try:
            from PySide6 import QtPrintSupport
        except ImportError:
            from PySide2 import QtPrintSupport
        printer = printer or QtPrintSupport.QPrinter()
        if not isinstance(printer, QtPrintSupport.QPrinter):
            printer = QtPrintSupport.QPrinter()
        if printer.outputFileName() == "":
            box = QtPrintSupport.QPrintDialog(printer, self)
            if box.exec() != QtWidgets.QDialog.Accepted:
                return False
        doc = QtGui.QTextDocument()
        doc.setPlainText(self.report_text())
        doc.print_(printer)
        return True

    def _show_times(self, *args):
        doc = App.ActiveDocument
        total = sum(t for _, t in self.times) or 1e-9
        g = self.graphics
        mode = self.order.currentIndex()
        if mode == 1:
            rows = sorted(self.times, key=lambda x: tree_order(x[0]))
        elif mode == 2:
            rows = sorted(self.times, key=lambda x: -g.get(x[0].Name, (0, 0))[1])
        else:
            rows = sorted(self.times, key=lambda x: -x[1])
        self.set_rows([((o.Label, _f(100.0 * t / total, 1), _f(t, 3), g.get(o.Name, (0, 0))[0], g.get(o.Name, (0, 0))[1]),
                        [(doc.Name, o.Name, "")]) for o, t in rows if doc is not None])

    def compute(self):
        doc = App.ActiveDocument
        self.sections.clear()
        if doc is None:
            self.times = []
            self.set_rows([])
            self.summary.setText("Open a part first.")
            return
        self.times = feature_times(doc)
        dev = None
        try:
            dev = App.ParamGet("User parameter:BaseApp/Preferences/Mod/Part").GetFloat("MeshDeviation", 0.5)
        except Exception:
            dev = None
        self.graphics = {}
        for o, _t in self.times:
            try:
                self.graphics[o.Name] = feature_graphics(o, dev)
            except Exception:
                self.graphics[o.Name] = (0, 0)
        self._show_times()
        for name, rows in performance_sections(doc, self.times):
            top = QtWidgets.QTreeWidgetItem([name, ""])
            f = top.font(0)
            f.setBold(True)
            top.setFont(0, f)
            for row, value in rows:
                top.addChild(QtWidgets.QTreeWidgetItem([row, value]))
            self.sections.addTopLevelItem(top)
            top.setExpanded(True)
        self.sections.resizeColumnToContents(0)
        total = sum(t for _, t in self.times)
        self.summary.setText("Total rebuild time: %s s. Click a feature to select it." % _f(total, 3))


@command("SWStyle_PerformanceEvaluation", "Performance Evaluation",
         "Rebuild time of every feature, slowest first.")
def performance_evaluation():
    return _show(PerformanceWindow)


try:
    watch_open_times()
except Exception as _error:
    App.Console.PrintLog("FreeCAD: open times: %s\n" % _error)


# ------------------------------------------------------------------ Symmetry Check
SYMMETRIC, ASYMMETRIC = (0.1, 0.7, 0.2), (0.9, 0.15, 0.1)


def _plane_from_selection():
    """(point, normal, name) of the picked flat face or plane where the view shows it, or None."""
    for name, shape, obj, place in picked_shapes():
        if obj.isDerivedFrom("App::Plane") or obj.isDerivedFrom("PartDesign::Plane"):
            return place.Base, place.Rotation.multVec(App.Vector(0, 0, 1)), obj.Label
        if shape is not None and shape.ShapeType == "Face" and shape.Surface.__class__.__name__ == "Plane":
            return shape.CenterOfMass, shape.normalAt(0, 0), name
    return None


def main_planes(objs):
    """(point, [normal of the Right, the Front, the Top Plane]) for bodies: their own planes where all of them share those (a
    body turned as a whole takes its planes along), else the model's."""
    places = []
    for obj in objs:
        place = obj.Placement if obj.isDerivedFrom("PartDesign::Body") else App.Placement()
        for box in part_containers(obj):
            place = box.Placement.multiply(place)
        places.append(place)
    place = places[0] if places and all(p.isSame(places[0], 1e-9) for p in places) else App.Placement()
    return place.Base, [place.Rotation.multVec(App.Vector(*way)) for way in ((1, 0, 0), (0, 1, 0), (0, 0, 1))]


def _outward(face, p):
    """The face's normal at p."""
    try:
        return face.normalAt(*face.Surface.parameter(p))
    except Exception:               # the tip of a cone has none
        return App.Vector()


class _Outline:
    """A face and places on it and along its edges, which tell its outline."""

    def __init__(self, face, near):
        self.face, self.near = face, near
        self.box = face.optimalBoundingBox(False, False)
        self.box.enlarge(2.0 * near + 0.01 * self.box.DiagonalLength)       # (it can be a little too small on a round face)
        self.marks, self.rims = None, None

    def measure(self):
        """(places inside, places on the edges)"""
        if self.marks is None:
            from . import wallspread
            face = self.face
            inside = [face.valueAt(u, v) for u, v, _area in wallspread.points(face, 6)]
            rim = []
            for edge in face.Edges:
                if not edge.Degenerated and not edge.isSeam(face):      # (a seam lies anywhere on a round face)
                    first, last = edge.ParameterRange
                    rim += [edge.valueAt(first + (last - first) * share) for share in (0.0, 0.21, 0.5, 0.83)]
            self.marks = inside, rim
        return self.marks

    def _beside_edge(self, p):
        """p is on one of the edges (asking those near it is quicker than asking the face)."""
        import Part
        if self.rims is None:
            self.rims = []
            for edge in self.face.Edges:
                if not edge.Degenerated:
                    box = edge.optimalBoundingBox(False, False)
                    box.enlarge(2.0 * self.near)
                    self.rims.append((box, edge))
        spot = None
        for box, edge in self.rims:
            if box.isInside(p):
                spot = spot or Part.Vertex(p)
                if edge.distToShape(spot)[0] <= self.near:
                    return True
        return False

    def _within(self, p):
        face = self.face
        try:
            u, v = face.Surface.parameter(p)
            if (face.Surface.value(u, v) - p).Length <= self.near and face.isPartOfDomain(u, v):
                return True
        except Exception as _fw_err:
            _fw_log("evaluate.py:symmetry", _fw_err)
        import Part
        return face.distToShape(Part.Vertex(p))[0] <= self.near

    def holds(self, inside, rim):
        return all(self.box.isInside(p) for p in inside + rim) and all(self._within(p) for p in inside) \
            and all(self._beside_edge(p) for p in rim)      # (not only on the face: a hole on one side has no partner)


def _matched(faces, others, near, moved, turned):
    """[True or False] for each of faces: moved, it is one of others, with the same outline and the part on the same side."""
    others = [_Outline(face, near) for face in others]
    out = []
    for face in faces:
        me = _Outline(face, near)
        inside, rim = me.measure()
        there = moved(inside), moved(rim)
        way = turned(_outward(face, inside[0]))
        # (not by the kind of surface or the area: in an imported part one side can be a plane and the other a spline that is as
        # flat, and FreeCAD's area of a ball's or a spline's face can be far off)
        out.append(any(other.holds(*there)
                       and way.dot(_outward(other.face, there[0][0])) >= 0.0        # (else the part is on the other side of it)
                       and me.holds(*[moved(points) for points in other.measure()]) for other in others))
    return out


def symmetric_faces(shape, base, normal, tol=1e-3, partners=None):
    """[True or False] for each face of shape: its mirror image is a face of the part, with the same outline. partners: the
    faces it may be the image of (those of every body that is checked); none: the shape's own."""
    normal = App.Vector(normal).normalize()
    return _matched(shape.Faces, shape.Faces if partners is None else partners, max(tol, 1e-5 * shape.BoundBox.DiagonalLength),
                    lambda points: [p - normal * (2.0 * (p - base).dot(normal)) for p in points],
                    lambda way: way - normal * (2.0 * way.dot(normal)))


def same_faces(shape, other, tol=1e-3):
    """[True or False] for each face of shape: other has the same face in the same place."""
    return _matched(shape.Faces, other.Faces, max(tol, 1e-5 * shape.BoundBox.DiagonalLength), lambda points: points, lambda way: way)


class SymmetryWindow(ReportWindow):
    """SolidWorks: Tools > Symmetry Check (HIDD_SYMCHECK_MAINPAGE.htm), manual face check."""

    def __init__(self):
        super().__init__("Symmetry Check", ["Faces", "Count"])
        self.recalc.setText("Check")
        self.colours = FaceColours()
        self.options.addWidget(QtWidgets.QLabel("Plane:"))
        self.plane = QtWidgets.QComboBox()
        self.plane.addItems(["Right Plane (YZ)", "Front Plane (XZ)", "Top Plane (XY)", "Selected plane or face"])
        self.options.addWidget(self.plane)
        self.options.addStretch(1)
        self.plane.currentIndexChanged.connect(self.refresh)

    def compute(self):
        self.colours.restore()
        pick = _plane_from_selection()
        if pick is not None:
            self.plane.blockSignals(True)
            self.plane.setCurrentIndex(3)
            self.plane.blockSignals(False)
        i = self.plane.currentIndex()
        if i == 3 and pick is None:
            self.summary.setText("Select a plane or a planar face, then press Check.")
            return
        objs = visible_bodies()
        point, normals = main_planes(objs)
        base, normal, name = pick if i == 3 else (point, normals[i], self.plane.currentText())
        sym = asym = 0
        shapes = [in_place(obj).Shape for obj in objs]
        for obj, shape in zip(objs, shapes):
            flags = symmetric_faces(shape, base, normal, partners=[f for one in shapes for f in one.Faces])
            sym += sum(flags)
            asym += len(flags) - sum(flags)
            self.colours.paint(obj, [SYMMETRIC if f else ASYMMETRIC for f in flags])
        self.set_rows([(("Symmetric faces", sym), []), (("Asymmetric faces", asym), [])])
        self.summary.setText("About %s: green faces have a mirror partner, red faces do not." % name)

    def cleanup(self):
        self.colours.restore()


@command("SWStyle_SymmetryCheck", "Symmetry Check",
         "Colors faces that are symmetric or asymmetric about a plane.")
def symmetry_check():
    return _show(SymmetryWindow)


# ------------------------------------------------------------------ Check
@command("SWStyle_Check", "Check",
         "Checks the selected bodies, or every visible body, for invalid geometry.")
def check():
    """SolidWorks: Tools > Evaluate > Check (HIDD_CHECK_ENTITY.htm), scope All by default."""
    if not Gui.Selection.getSelection():
        doc = App.ActiveDocument
        for obj in visible_bodies():
            Gui.Selection.addSelection(doc.Name, obj.Name)
    Gui.runCommand("Part_CheckGeometry", 0)


# ------------------------------------------------------------------ registration
class _Cmd:
    def __init__(self, name):
        self.name = name

    def GetResources(self):
        menu, tip, _ = COMMANDS[self.name]
        return {"MenuText": menu, "ToolTip": tip, "CmdType": "ForEdit"}

    def Activated(self):
        COMMANDS[self.name][2]()

    def IsActive(self):
        return App.ActiveDocument is not None


_installed = False


def install():
    """Adds the SWStyle_* evaluate commands to FreeCAD (once)."""
    global _installed
    if _installed:
        return
    for name in COMMANDS:
        if Gui.Command.get(name) is None:
            Gui.addCommand(name, _Cmd(name))
    _installed = True
    try:
        from . import evalpm        # the tools' full SolidWorks boxes and PropertyManagers
        evalpm.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Evaluate boxes: %s\n" % error)


def close_all():
    for win in list(_OPEN.values()):
        try:
            win.close()
        except Exception as _fw_err:
            _fw_log("evaluate.py:1276", _fw_err)
