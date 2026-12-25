# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Insert > Assembly Feature > Linear Pattern, Circular Pattern, Mirror, Table Driven
Pattern and Sketch Driven Pattern: copies of assembly cuts and holes, made in the assembly only
(the part files stay as they are), cutting every component the copies reach.

A pattern is an assembly feature (asmfeature.Feature) whose cut is the copies of its Features to
Pattern: LPattern1, CirPattern1, Mirror1, TPattern1, SketchPattern1 in the tree, after the features
they copy. The seed stays as it is; editing the seed moves its copies."""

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

from . import asmcore as ac
from . import asmfeature as af
from . import pmlength, unitbox

V = App.Vector
NAMES = {"LPattern": "LPattern", "CPattern": "CirPattern", "MPattern": "Mirror", "TPattern": "TPattern",
         "SPattern": "SketchPattern"}
TITLES = {"LPattern": "Linear Pattern", "CPattern": "Circular Pattern", "MPattern": "Mirror",
          "TPattern": "Table Driven Pattern", "SPattern": "Sketch Driven Pattern"}
ICONS = {"LPattern": "PartDesign_LinearPattern", "CPattern": "PartDesign_PolarPattern", "MPattern": "PartDesign_Mirrored",
         "TPattern": "PartDesign_LinearPattern", "SPattern": "PartDesign_LinearPattern"}
FAMILIES = {"LPattern": "FEATURES_LINEAR_PATTERN", "CPattern": "FEATURES_CIRCULAR_PATTERN", "MPattern": "FEATURES_MIRROR",
            "TPattern": "FEATURES_TABLE_DRIVEN_PATTERN", "SPattern": "FEATURES_SKETCH_DRIVEN_PATTERN"}
PROPS = (
    ("App::PropertyLinkList", "Sources", "Pattern", "Features to Pattern"),
    ("App::PropertyVector", "Dir1", "Pattern", "Direction 1"),
    ("App::PropertyLength", "Spacing1", "Pattern", "Direction 1 spacing"),
    ("App::PropertyInteger", "Count1", "Pattern", "Direction 1 instances"),
    ("App::PropertyVector", "Dir2", "Pattern", "Direction 2"),
    ("App::PropertyLength", "Spacing2", "Pattern", "Direction 2 spacing"),
    ("App::PropertyInteger", "Count2", "Pattern", "Direction 2 instances (1: no Direction 2)"),
    ("App::PropertyVector", "AxisPoint", "Pattern", "Circular pattern axis: a point"),
    ("App::PropertyVector", "AxisDir", "Pattern", "Circular pattern axis: direction"),
    ("App::PropertyAngle", "PatternAngle", "Pattern", "Circular pattern angle"),
    ("App::PropertyBool", "EqualSpacing", "Pattern", "Circular pattern: equal spacing"),
    ("App::PropertyVector", "MirrorBase", "Pattern", "Mirror plane: a point"),
    ("App::PropertyVector", "MirrorNormal", "Pattern", "Mirror plane: normal"),
    ("App::PropertyVectorList", "Offsets", "Pattern", "Table driven pattern: X, Y, Z of each instance"),
)


def is_pattern(obj):
    return getattr(obj, af.FEATURE_PROP, "") in NAMES


def _props(obj):
    for typ, name, group, tip in PROPS:
        if not hasattr(obj, name):
            obj.addProperty(typ, name, group, tip)


# ---------------------------------------------------------------- geometry
def seed_solid(feat, asm):
    """The cut a feature makes, as one shape (a Hole Series: its holes together)."""
    import Part
    kind = getattr(feat, af.FEATURE_PROP, "")
    if kind == "Series":
        solids = [s for _c, s in af.series_tools(feat, asm)]
        return Part.makeCompound(solids) if solids else None
    return af.tool(feat, asm)


def sketch_points(sketch):
    place = sketch.getGlobalPlacement()
    out = []
    for i, g in enumerate(sketch.Geometry):
        if g.TypeId == "Part::GeomPoint" and not sketch.getConstruction(i):
            out.append(place.multVec(V(g.X, g.Y, g.Z)))
    return out


def _along(a, b):
    return a is not None and b is not None and a.cross(b).Length < 1e-6


def _cut_direction(f):
    """The unit direction a feature is cut in (its depth), or None where it has no single one."""
    kind = getattr(f, af.FEATURE_PROP, "")
    if kind in ("Hole", "Wizard", "Series"):
        found = [V(f.Normal)]
        if kind == "Wizard":        # holes on a round face: each its own way
            import json
            try:
                found += [V(*n) for n in json.loads(f.Spec or "{}").get("normals") or []]
            except (ValueError, TypeError, AttributeError):
                return None
    elif kind == "Extrude" and f.Profile is not None:
        found = [f.Profile.getGlobalPlacement().Rotation.multVec(V(0, 0, 1))]
    elif is_pattern(f):
        d = _common_direction(f)
        if d is None:
            return None
        found = [d]
        for how, *at in _moves(f, V()) if kind in ("CPattern", "MPattern") else ():
            if how == "turn":
                found.append(App.Rotation(at[1], at[2]).multVec(d))
            else:
                m = V(at[1]).normalize()
                found.append(d - m * (2 * d.dot(m)))
    else:
        return None
    if any(d.Length < 1e-9 for d in found):
        return None
    found = [V(d).normalize() for d in found]
    return found[0] if all(_along(found[0], d) for d in found) else None


def family(feat, on, dependents=False):
    """feat and the assembly features that Suppress (on) or Unsuppress takes along, as SOLIDWORKS and as in a part: with
    a hole go the patterns made of it, also through another pattern; with a pattern come the features it is made of.
    dependents: Unsuppress with Dependents, the patterns come back too. Anything else is alone."""
    if not af.is_feature(feat):
        return [feat]
    out = [feat]
    if not on:
        for f in out:           # (it grows while it is walked)
            out += [s for s in getattr(f, "Sources", None) or [] if s not in out]
    if on or dependents:
        below = [feat]
        for f in below:
            below += [p for p in f.InList if is_pattern(p) and f in p.Sources and p not in below]
        out += [p for p in below if p not in out]
    return out


def _common_direction(feat):
    found = [_cut_direction(f) for f in feat.Sources if f is not feat]
    return found[0] if found and all(_along(found[0], d) for d in found) else None


def level_direction(feat):
    """The direction a Sketch or Table Driven copy is not moved in, so that it keeps the depth of its seed: the
    sketch's normal, or the direction the seeds of a table are cut in (None: seeds cut in different directions).
    Up to 0.5.4 the middle of the seed's tool was put at the height of the point: a blind hole was copied half as
    deep, and a Through All counterbore, whose tool is as long as the assembly, lost its head."""
    kind = getattr(feat, af.FEATURE_PROP, "")
    if kind == "SPattern" and feat.Profile is not None:
        return feat.Profile.getGlobalPlacement().Rotation.multVec(V(0, 0, 1))
    return _common_direction(feat) if kind == "TPattern" else None


def _level_shifts(feat, points, reference):
    n = level_direction(feat)
    shifts = [p - reference for p in points]
    if n is not None:
        shifts = [s - n * s.dot(n) for s in shifts]
    return [("shift", s) for s in shifts if s.Length > 1e-6]


def _moves(feat, reference):
    """Where the pattern puts its copies: ("shift", vector), ("turn", point, axis, degrees) or ("mirror", point, normal)."""
    kind = getattr(feat, af.FEATURE_PROP)
    out = []
    if kind == "LPattern":
        d1, d2 = V(feat.Dir1), V(feat.Dir2)
        n1, n2 = max(1, feat.Count1), max(1, feat.Count2) if d2.Length > 1e-9 else 1
        if d1.Length < 1e-9:
            return []
        d1.normalize()
        if d2.Length > 1e-9:
            d2.normalize()
        s1, s2 = float(feat.Spacing1), float(feat.Spacing2)
        for i in range(n1):
            for k in range(n2):
                if i == 0 and k == 0:
                    continue
                out.append(("shift", d1 * (s1 * i) + d2 * (s2 * k)))
    elif kind == "CPattern":
        axis = V(feat.AxisDir)
        n = max(1, feat.Count1)
        if axis.Length < 1e-9 or n < 2:
            return []
        total = float(feat.PatternAngle)
        if feat.EqualSpacing:
            step = total / n if abs(total - 360.0) < 1e-6 else total / (n - 1)
        else:
            step = total
        out = [("turn", V(feat.AxisPoint), axis, step * i) for i in range(1, n)]
    elif kind == "MPattern":
        normal = V(feat.MirrorNormal)
        if normal.Length < 1e-9:
            return []
        out.append(("mirror", V(feat.MirrorBase), normal))
    elif kind == "TPattern":
        out = _level_shifts(feat, [V(p) for p in feat.Offsets], reference)
    elif kind == "SPattern" and feat.Profile is not None:
        out = _level_shifts(feat, sketch_points(feat.Profile), reference)
    return out


def copies(feat, asm, solid, reference=None):
    """The copies of solid the pattern makes (the seed itself left out)."""
    if reference is None:
        reference = solid.BoundBox.Center if getattr(feat, af.FEATURE_PROP) == "SPattern" else V()
    out = []
    for how, *at in _moves(feat, reference):
        if how == "shift":
            out.append(solid.translated(at[0]))
        elif how == "turn":
            s = solid.copy()
            s.rotate(*at)
            out.append(s)
        else:
            out.append(solid.mirror(*at))
    return out


# A Hole Series has another hole in each part: head, clearance, tap. Its copies are made as the series itself is, part by
# part at the new places. All its pieces together went into every part up to 0.5.4: the copies of a tapped hole had the
# clearance size.
def has_series(feat):
    """The pattern copies a Hole Series, itself or through another pattern."""
    return any(getattr(f, af.FEATURE_PROP, "") == "Series" or (is_pattern(f) and has_series(f))
               for f in getattr(feat, "Sources", None) or [] if f is not feat)


def series_places(feat, asm):
    """[(Hole Series, point, normal, the component whose own hole it goes on from or "")]: the places of the copies."""
    seeds = []
    for f in feat.Sources:
        if f is feat:
            continue
        if getattr(f, af.FEATURE_PROP, "") == "Series":
            seeds += [(f, p, n, hole) for p, n, hole in af.series_spots(f)]
        elif is_pattern(f):
            seeds += series_places(f, asm)
    out = []
    for how, *at in _moves(feat, _reference(feat, asm) or V()):
        for f, p, n, hole in seeds:
            if how == "shift":
                p = p + at[0]
            elif how == "turn":
                turn = App.Rotation(at[1], at[2])
                p, n = at[0] + turn.multVec(p - at[0]), turn.multVec(n)
            else:
                m = V(at[1]).normalize()
                p, n = p - m * (2 * (p - at[0]).dot(m)), n - m * (2 * n.dot(m))
            out.append((f, p, n, hole))
    return out


def series_pieces(feat, asm):
    """[(component, shape)]: what the copies of a Hole Series cut out of each component, once each."""
    import Part
    places = {}
    for f, *place in series_places(feat, asm):
        places.setdefault(f.Name, (f, []))[1].append(place)
    found = {}
    for f, at in places.values():
        for comp, solid in af.copied_series_tools(f, asm, at, feat):
            found.setdefault(comp.Name, (comp, []))[1].append(solid)
    return [(comp, solids[0] if len(solids) == 1 else Part.makeCompound(solids)) for comp, solids in found.values()]


def _reference(feat, asm):
    return reference_point(feat, asm) if getattr(feat, af.FEATURE_PROP) in ("SPattern", "TPattern") else None


def reference_point(feat, asm):
    """Sketch / Table Driven: the seed's centroid (SolidWorks' default reference point)."""
    pts = []
    n = level_direction(feat)
    flat = App.Rotation(n, V(0, 0, 1)) if n is not None else App.Rotation()
    for f in feat.Sources:
        s = seed_solid(f, asm)
        if s is not None and not s.isNull():
            # measured square to the cut: in a turned assembly the box of a counterbore is not centred on its axis
            c = s.transformed(App.Placement(V(), flat).toMatrix()).BoundBox.Center
            pts.append(flat.inverted().multVec(c))
    if not pts:
        return V()
    c = V()
    for p in pts:
        c += p
    return c * (1.0 / len(pts))


def pattern_tool(feat, asm=None, series=True):
    """The copies as one shape. series=False: without those of a Hole Series (series_pieces has them part by part)."""
    import Part
    asm = asm or ac.assembly_of(feat.Document)
    ref = _reference(feat, asm)
    shapes = []
    for f in feat.Sources:
        if f is feat or (not series and getattr(f, af.FEATURE_PROP, "") == "Series"):
            continue
        s = pattern_tool(f, asm, False) if not series and is_pattern(f) else seed_solid(f, asm)
        if s is None or s.isNull():
            continue
        shapes += copies(feat, asm, s, ref)
    shapes = [s for s in shapes if s is not None and not s.isNull()]
    return Part.makeCompound(shapes) if shapes else None


def make(asm, kind, values):
    feat = asm.newObject("App::FeaturePython", "AsmCut")
    af.Feature(feat, kind)
    _props(feat)
    feat.Count1, feat.Count2, feat.PatternAngle, feat.EqualSpacing = 2, 1, 360.0, True
    if App.GuiUp and feat.ViewObject is not None:
        af.ViewProviderFeature(feat.ViewObject)
        feat.ViewObject.Visibility = True
    feat.Label = af._next_label(asm, NAMES[kind])
    set_values(feat, values)
    af.update(feat, True)
    asm.Document.recompute()
    return feat


def set_values(feat, values):
    _props(feat)
    af._extra(feat)
    for key, value in values.items():
        if key == "Scope":
            value = [c.Name for c in value]
        setattr(feat, key, value)
    sk = values.get("Profile")
    if sk is not None and App.GuiUp and sk.ViewObject is not None:
        sk.ViewObject.Visibility = False


# ---------------------------------------------------------------- picks
def _geometry(asm, root, sub):
    """(kind, point, direction) of a pick: 'line' (an edge or axis), 'plane' (a flat face or a
    plane), 'circle' (a round edge or face: its axis), or None."""
    ref = ac.reference(asm, root, sub) if root is not None and sub else None
    shape = ac.element(*ref) if ref is not None else None
    if shape is None and root is not None:
        try:
            obj = root.getSubObject(sub, retType=1) if sub else root
            plc = root.getSubObject(sub, retType=3) if sub else root.Placement
        except Exception:
            obj, plc = None, None
        if obj is not None and plc is not None:
            if obj.TypeId == "App::Line" or obj.isDerivedFrom("PartDesign::Line"):
                return "line", plc.Base, plc.Rotation.multVec(V(1, 0, 0)) if obj.TypeId == "App::Line" else plc.Rotation.multVec(V(0, 0, 1))
            if obj.TypeId == "App::Plane" or obj.isDerivedFrom("PartDesign::Plane"):
                return "plane", plc.Base, plc.Rotation.multVec(V(0, 0, 1))
            try:
                shape = obj.getSubObject(sub.split(".")[-1]) if sub else None
            except Exception:
                shape = None
    if shape is None:
        return None
    if shape.ShapeType == "Edge":
        c = shape.Curve
        if c.TypeId == "Part::GeomLine" or c.TypeId == "Part::GeomLineSegment":
            a, b = shape.Vertexes[0].Point, shape.Vertexes[-1].Point
            return "line", a, b - a
        if hasattr(c, "Axis") and hasattr(c, "Center"):
            return "circle", V(c.Center), V(c.Axis)
        return None
    if shape.ShapeType == "Face":
        s = shape.Surface
        if s.TypeId == "Part::GeomPlane":
            u, v = s.parameter(shape.CenterOfMass)
            return "plane", shape.CenterOfMass, shape.normalAt(u, v)
        if hasattr(s, "Axis") and hasattr(s, "Center"):
            return "circle", V(s.Center), V(s.Axis)
        try:
            if hasattr(s, "Axis"):
                return "circle", V(s.Location if hasattr(s, "Location") else s.Center), V(s.Axis)
        except Exception as _fw_err:
            _fw_log("asmfpattern.py:238", _fw_err)
    return None


def _feature_at(asm, root, sub):
    """The assembly cut that made the clicked face or edge of a component, or None."""
    if root is None or not sub or not sub.split(".")[-1].startswith(("Face", "Edge")):
        return None
    try:
        shape = root.getSubObject(sub)
        if shape is None or shape.isNull():
            return None
        shape = shape.copy()            # a click gives the assembly's own place too: back to its axes, as the tools are
        shape.Placement = asm.Placement.inverse().multiply(shape.Placement)
        face = shape.ShapeType == "Face"
        for feat in reversed(af.features(asm)):         # the last one made is the one on top
            if af.is_suppressed(feat):
                continue
            solid = af.tool(feat, asm)
            if solid is None or not solid.BoundBox.intersect(shape.BoundBox):
                continue
            for wall in solid.Faces:
                if not wall.BoundBox.intersect(shape.BoundBox):
                    continue
                if type(wall.Surface) is type(shape.Surface) and shape.common(wall).Area > 1e-6 if face \
                        else wall.common(shape).Length > 1e-6:
                    return feat
    except Exception as _fw_err:
        _fw_log("asmfpattern.py:feature at", _fw_err)
    return None


def _pick_text(root, sub):
    if root is None:
        return ""
    return "%s@%s" % (sub.rstrip(".").split(".")[-1] if sub else root.Label, root.Label)


# ---------------------------------------------------------------- PropertyManager
class PatternPanel(af._FeaturePanel):
    """One PM per pattern kind, as SolidWorks: the kind's direction / axis / plane / table /
    sketch box, then Features to Pattern."""

    def __init__(self, asm, kind, feat=None, seeds=()):
        from . import asmpm
        self._start(asm, kind, feat)
        self.sources = list(feat.Sources) if feat is not None else [s for s in seeds if af.is_feature(s)]
        self.dir1 = V(feat.Dir1) if feat is not None else None
        self.dir2 = V(feat.Dir2) if feat is not None and V(feat.Dir2).Length > 1e-9 else None
        self.axis = (V(feat.AxisPoint), V(feat.AxisDir)) if feat is not None and V(feat.AxisDir).Length > 1e-9 else None
        self.plane = (V(feat.MirrorBase), V(feat.MirrorNormal)) if feat is not None and V(feat.MirrorNormal).Length > 1e-9 else None
        self.sketch = feat.Profile if feat is not None else None
        self.form = []
        style = asmpm.PICK_STYLE.replace("QListWidget", "QLineEdit")
        self.active = None

        def pick_box(name, text=""):
            w = QtWidgets.QLineEdit(text)
            w.setObjectName(name)
            w.setReadOnly(True)
            w.setStyleSheet(style)
            w.installEventFilter(self._focus)
            return w

        self._focus = _Focus(self)
        if kind == "LPattern":
            box, lay = asmpm._box("Direction 1", TITLES[kind], FAMILIES[kind])
            self.dir1_box = pick_box("FW_AsmPatDir1", "(picked)" if self.dir1 is not None else "")
            lay.addWidget(self.dir1_box)
            self.rev1 = QtWidgets.QCheckBox("Reverse Direction")
            from . import pmvalues
            self.rev1.setIcon(pmvalues.reverse_icon())     # SolidWorks' Reverse Direction picture (PM thread, pkg83)
            from . import pmvalues
            self.rev1.setIcon(pmvalues.reverse_icon())     # SolidWorks' Reverse Direction picture (PM thread, pkg83)
            self.rev1.setObjectName("FW_AsmPatRev1")
            lay.addWidget(self.rev1)
            form = QtWidgets.QFormLayout()
            self.spacing1 = af._spin("FW_AsmPatSpacing1", float(feat.Spacing1) if feat is not None else 10.0)
            self.count1 = _count("FW_AsmPatCount1", feat.Count1 if feat is not None else 2)
            form.addRow("Spacing:", self.spacing1)
            form.addRow("Number of Instances:", self.count1)
            lay.addLayout(form)
            box2, lay2 = asmpm._box("Direction 2")
            self.use2 = QtWidgets.QCheckBox("Direction 2")
            self.use2.setObjectName("FW_AsmPatUse2")
            self.use2.setChecked(self.dir2 is not None)
            lay2.addWidget(self.use2)
            self.dir2_box = pick_box("FW_AsmPatDir2", "(picked)" if self.dir2 is not None else "")
            lay2.addWidget(self.dir2_box)
            self.rev2 = QtWidgets.QCheckBox("Reverse Direction")
            from . import pmvalues
            self.rev2.setIcon(pmvalues.reverse_icon())     # SolidWorks' Reverse Direction picture (PM thread, pkg83)
            self.rev2.setObjectName("FW_AsmPatRev2")
            lay2.addWidget(self.rev2)
            form2 = QtWidgets.QFormLayout()
            self.spacing2 = af._spin("FW_AsmPatSpacing2", float(feat.Spacing2) if feat is not None and float(feat.Spacing2) > 0 else 10.0)
            self.count2 = _count("FW_AsmPatCount2", feat.Count2 if feat is not None and feat.Count2 > 1 else 2)
            form2.addRow("Spacing:", self.spacing2)
            form2.addRow("Number of Instances:", self.count2)
            lay2.addLayout(form2)
            for w in (self.dir2_box, self.rev2, self.spacing2, self.count2):
                w.setEnabled(self.use2.isChecked())
            self.use2.toggled.connect(lambda on: [w.setEnabled(on) for w in (self.dir2_box, self.rev2, self.spacing2, self.count2)])
            self.use2.toggled.connect(lambda on: self._activate(self.dir2_box if on else self.dir1_box))
            self.form += [box, box2]
            self.active = self.dir1_box
        elif kind == "CPattern":
            box, lay = asmpm._box("Parameters", TITLES[kind], FAMILIES[kind])
            self.axis_box = pick_box("FW_AsmPatAxis", "(picked)" if self.axis is not None else "")
            lay.addWidget(self.axis_box)
            self.rev1 = QtWidgets.QCheckBox("Reverse Direction")
            from . import pmvalues
            self.rev1.setIcon(pmvalues.reverse_icon())     # SolidWorks' Reverse Direction picture (PM thread, pkg83)
            from . import pmvalues
            self.rev1.setIcon(pmvalues.reverse_icon())     # SolidWorks' Reverse Direction picture (PM thread, pkg83)
            self.rev1.setObjectName("FW_AsmPatRev1")
            lay.addWidget(self.rev1)
            form = QtWidgets.QFormLayout()
            self.angle = QtWidgets.QDoubleSpinBox()
            self.angle.setObjectName("FW_AsmPatAngle")
            self.angle.setRange(0.01, 360.0)
            self.angle.setSuffix("deg")
            self.angle.setValue(float(feat.PatternAngle) if feat is not None else 360.0)
            self.count1 = _count("FW_AsmPatCount1", feat.Count1 if feat is not None else 4)
            form.addRow("Angle:", self.angle)
            form.addRow("Number of Instances:", self.count1)
            lay.addLayout(form)
            self.equal = QtWidgets.QCheckBox("Equal spacing")
            self.equal.setObjectName("FW_AsmPatEqual")
            self.equal.setChecked(feat.EqualSpacing if feat is not None else True)
            lay.addWidget(self.equal)
            self.form.append(box)
            self.active = self.axis_box
        elif kind == "MPattern":
            box, lay = asmpm._box("Mirror Face/Plane", TITLES[kind], FAMILIES[kind])
            self.plane_box = pick_box("FW_AsmPatPlane", "(picked)" if self.plane is not None else "")
            lay.addWidget(self.plane_box)
            self.form.append(box)
            self.active = self.plane_box
        elif kind == "TPattern":
            box, lay = asmpm._box("Points (X, Y, Z of each instance)", TITLES[kind], FAMILIES[kind])
            self.table = QtWidgets.QTableWidget(0, 3)
            self.table.setObjectName("FW_AsmPatTable")
            self.table.setHorizontalHeaderLabels(["X", "Y", "Z"])
            self._unit = pmlength.unit(self.doc)
            self.table.setToolTip("X, Y and Z in %s. Another unit can be typed after the number." % self._unit[0])
            self.table.itemChanged.connect(self._point_typed)
            lay.addWidget(self.table)
            add = QtWidgets.QPushButton("Add Point")
            add.setObjectName("FW_AsmPatAddRow")
            add.clicked.connect(lambda: self.add_row())
            lay.addWidget(add)
            if feat is not None:
                for p in feat.Offsets:
                    self.add_row(p)
            self.reference = QtWidgets.QLabel("Copies keep the depth of the original feature: the value along its depth "
                                              "is not used.")
            self.reference.setObjectName("FW_AsmPatReference")
            self.reference.setWordWrap(True)
            lay.addWidget(self.reference)
            self.form.append(box)
        elif kind == "SPattern":
            box, lay = asmpm._box("Selections", TITLES[kind], FAMILIES[kind])
            lay.addWidget(QtWidgets.QLabel("Reference Sketch:"))
            self.sketch_box = pick_box("FW_AsmPatSketch", self.sketch.Label if self.sketch is not None else "")
            lay.addWidget(self.sketch_box)
            lay.addWidget(QtWidgets.QLabel("Reference point: Centroid"))
            self.form.append(box)
            self.active = self.sketch_box
        fbox, flay = asmpm._box("Features to Pattern" if kind != "MPattern" else "Features to Mirror")
        self.list = QtWidgets.QListWidget()
        self.list.setObjectName("FW_AsmPatFeatures")
        self.list.setStyleSheet(asmpm.PICK_STYLE)
        self.list.setFixedHeight(asmpm._rows(self.list, 4))
        self.list.installEventFilter(self._focus)
        for s in self.sources:
            self.list.addItem(s.Label)
        self._say_level()
        flay.addWidget(self.list)
        self._error_label(flay)
        self.form.append(fbox)
        if self.active is None or (not self.sources and feat is None and kind == "TPattern"):
            self.active = self.list
        self._activate(self.active)
        Gui.Selection.addObserver(self, 0)

    def add_row(self, p=None):
        r = self.table.rowCount()
        self.table.insertRow(r)
        for k in range(3):
            item = QtWidgets.QTableWidgetItem()
            self.table.setItem(r, k, item)
            self._set_point(item, p[k] if p is not None else 0.0)
        return r

    def _set_point(self, item, mm):
        """A cell of the point table: it keeps the value in mm and shows it in the assembly's length unit."""
        old = self.table.blockSignals(True)
        try:
            item.setData(QtCore.Qt.UserRole, mm)
            item.setText("" if mm is None else "%.6g" % (mm / self._unit[1]))
        finally:
            self.table.blockSignals(old)

    def _point_typed(self, item):
        """A bare number is in the assembly's unit, 25mm and 1in are taken as typed; what is no length changes
        nothing. An emptied row is left out of the pattern."""
        text = item.text().strip()
        value = unitbox.parse_length(text.lstrip("="), *self._unit) if text else None
        self._set_point(item, value if value is not None or not text else item.data(QtCore.Qt.UserRole))

    def _activate(self, w):
        for b in self._pick_boxes():
            b.setProperty("fwActive", b is w)
            b.setStyleSheet(b.styleSheet())
        self.active = w

    def _pick_boxes(self):
        return [getattr(self, n) for n in ("dir1_box", "dir2_box", "axis_box", "plane_box", "sketch_box", "list") if hasattr(self, n)]

    def _add_source(self, obj):
        if obj is not None and af.is_feature(obj) and obj not in self.sources and obj is not self.feat:
            self.sources.append(obj)
            self.list.addItem(obj.Label)
            self._say_level()
            return True
        return False

    def _say_level(self):
        """Table Driven: the line about the depth, shown where the picked features have one."""
        if self.kind == "TPattern":
            found = [_cut_direction(f) for f in self.sources]
            self.reference.setVisible(bool(found) and all(_along(found[0], d) for d in found))

    def _pick(self, root, sub, point):
        if root is None:
            return
        target = root
        if sub:
            try:
                target = root.getSubObject(sub, retType=1) or root
            except Exception:
                target = root
        if af.is_feature(target) or af.is_feature(root):
            self._add_source(target if af.is_feature(target) else root)
            return
        if self.kind == "SPattern":
            sk = target if target.isDerivedFrom("Sketcher::SketchObject") else None
            if sk is None:
                try:
                    path = root.getSubObjectList(sub) if sub else [root]
                    sk = next((o for o in reversed(path) if o.isDerivedFrom("Sketcher::SketchObject")), None)
                except Exception:
                    sk = None
            if sk is not None:
                self.sketch = sk
                self.sketch_box.setText(sk.Label)
                self._activate(self.list)
            return
        if self.active is self.list:
            # Features to Pattern is the box in use: a click on a cut's face adds the cut (SolidWorks). It took the
            # place of the direction, the axis or the plane already picked.
            feat = _feature_at(self.asm, root, sub)
            if feat is not None and feat is not self.feat:
                self._add_source(feat)
                self.error.hide()
                return
            if {"LPattern": self.dir1, "CPattern": self.axis, "MPattern": self.plane}.get(self.kind) is not None:
                return
        g = _geometry(self.asm, root, sub)
        if g is None:
            return
        kind, p, d = g
        text = _pick_text(root, sub)
        if self.kind == "LPattern" and kind in ("line", "plane"):
            if self.active is getattr(self, "dir2_box", None) and self.use2.isChecked():
                self.dir2 = V(d)
                self.dir2_box.setText(text)
                self._activate(self.list)
            else:
                self.dir1 = V(d)
                self.dir1_box.setText(text)
                self._activate(self.dir2_box if self.use2.isChecked() and self.dir2 is None else self.list)
        elif self.kind == "CPattern" and kind in ("line", "circle"):
            self.axis = (V(p), V(d))
            self.axis_box.setText(text)
            self._activate(self.list)
        elif self.kind == "MPattern" and kind == "plane":
            self.plane = (V(p), V(d))
            self.plane_box.setText(text)
            self._activate(self.list)
        self.error.hide()

    def values(self):
        out = {"Sources": list(self.sources), "AutoSelect": True}
        if self.kind == "LPattern":
            d1 = V(self.dir1) * (-1 if self.rev1.isChecked() else 1)
            out.update({"Dir1": d1, "Spacing1": self.spacing1.value(), "Count1": self.count1.value()})
            if self.use2.isChecked() and self.dir2 is not None:
                out.update({"Dir2": V(self.dir2) * (-1 if self.rev2.isChecked() else 1),
                            "Spacing2": self.spacing2.value(), "Count2": self.count2.value()})
            else:
                out.update({"Dir2": V(), "Count2": 1})
        elif self.kind == "CPattern":
            out.update({"AxisPoint": self.axis[0], "AxisDir": self.axis[1] * (-1 if self.rev1.isChecked() else 1),
                        "PatternAngle": self.angle.value(), "Count1": self.count1.value(),
                        "EqualSpacing": self.equal.isChecked()})
        elif self.kind == "MPattern":
            out.update({"MirrorBase": self.plane[0], "MirrorNormal": self.plane[1]})
        elif self.kind == "TPattern":
            pts = []
            for r in range(self.table.rowCount()):
                xyz = [self.table.item(r, k).data(QtCore.Qt.UserRole) for k in range(3)]
                if any(c is not None for c in xyz):
                    pts.append(V(*[c or 0.0 for c in xyz]))
            out["Offsets"] = pts
        elif self.kind == "SPattern":
            out["Profile"] = self.sketch
        return out

    def accept(self):
        if not self.sources:
            return self._fail("Pick the assembly features to pattern in the FeatureManager tree.")
        if self.kind == "LPattern" and self.dir1 is None:
            return self._fail("Pick an edge or a face for Direction 1.")
        if self.kind == "CPattern" and self.axis is None:
            return self._fail("Pick an axis, a round edge or a round face for the pattern axis.")
        if self.kind == "MPattern" and self.plane is None:
            return self._fail("Pick the plane or flat face to mirror about.")
        if self.kind == "SPattern" and self.sketch is None:
            return self._fail("Pick the sketch whose points place the copies.")
        if self.kind == "TPattern" and not self.values()["Offsets"]:
            return self._fail("Add the points of the copies.")
        values = self.values()
        self._close()
        if self.feat is None:
            self.doc.openTransaction(TITLES[self.kind])
            self.feat = make(self.asm, self.kind, values)
        else:
            set_values(self.feat, values)
            af.update(self.feat, True)
            self.feat.touch()
            self.doc.recompute()
        self.doc.commitTransaction()
        Gui.Control.closeDialog()
        af._refresh()
        return True


class _Focus(QtCore.QObject):
    """A click in a pick box makes it the one the next pick goes to (SolidWorks' pink box)."""

    def __init__(self, panel):
        super().__init__()
        self.panel = panel

    def eventFilter(self, obj, event):
        if isinstance(event, QtCore.QEvent) and event.type() in (QtCore.QEvent.MouseButtonPress, QtCore.QEvent.FocusIn):
            self.panel._activate(obj)
        return False


def _count(name, value):
    box = QtWidgets.QSpinBox()
    box.setObjectName(name)
    box.setRange(1, 1000)
    box.setValue(int(value))
    return box


# ---------------------------------------------------------------- commands
def _picked_features():
    """The assembly features picked (in the tree), the seeds of a new pattern."""
    out = []
    for obj in Gui.Selection.getSelection():
        if af.is_feature(obj) and obj not in out:
            out.append(obj)
    for sel in Gui.Selection.getSelectionEx("", 0):
        for sub in sel.SubElementNames or [""]:
            try:
                obj = sel.Object.getSubObject(sub, retType=1) if sub else sel.Object
            except Exception:
                obj = None
            if obj is not None and af.is_feature(obj) and obj not in out:
                out.append(obj)
    return out


class _PatternCommand:
    KIND = "LPattern"

    def GetResources(self):
        return {"MenuText": TITLES[self.KIND], "Pixmap": ICONS[self.KIND],
                "ToolTip": "%s of assembly cuts and holes, in the assembly only." % TITLES[self.KIND]}

    def Activated(self):
        from . import asmtools
        asm = asmtools._assembly()
        if asm is None:
            return
        af._show(PatternPanel(asm, self.KIND, seeds=_picked_features()))

    def IsActive(self):
        asm = ac.assembly_of(App.ActiveDocument) if App.ActiveDocument is not None else None
        # SolidWorks keeps these live with no assembly feature yet: the PM opens and asks for one
        return asm is not None


def _command(kind):
    return type("AsmPattern_" + kind, (_PatternCommand,), {"KIND": kind})


COMMAND_NAMES = {"LPattern": "SWStyle_AsmLinearPattern", "CPattern": "SWStyle_AsmCircularPattern",
                 "MPattern": "SWStyle_AsmMirror", "TPattern": "SWStyle_AsmTableDrivenPattern",
                 "SPattern": "SWStyle_AsmSketchDrivenPattern"}
COMMANDS = tuple((COMMAND_NAMES[k], _command(k)) for k in NAMES)
CATALOG = tuple(("Asm" + COMMAND_NAMES[k][len("SWStyle_Asm"):], TITLES[k], COMMAND_NAMES[k], FAMILIES[k],
                 "%s of assembly cuts and holes, in the assembly only." % TITLES[k]) for k in NAMES)


def install():
    """Teaches asmfeature the pattern kinds: names, icons, their cut and their PM."""
    if getattr(af, "_fw_patterns", False):
        return
    for k in NAMES:
        af.KINDS[k] = NAMES[k]
        af.ICONS[k] = ICONS[k]
    tool0, edit0 = af.tool, af.edit

    def tool(feat, asm=None):
        if is_pattern(feat):
            return pattern_tool(feat, asm)
        return tool0(feat, asm)

    def edit(feat):
        if is_pattern(feat):
            asm = ac.assembly_of(feat.Document)
            return af._show(PatternPanel(asm, getattr(feat, af.FEATURE_PROP), feat=feat)) if asm is not None else None
        return edit0(feat)
    af.tool, af.edit = tool, edit
    af._fw_patterns = True
