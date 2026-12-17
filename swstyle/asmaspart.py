# SPDX-License-Identifier: LGPL-2.1-or-later
"""asmaspart-050: Save an assembly as a part (File > Save As, type FreeCAD Part).

SolidWorks (File > Save As, Save as type Part; the Save Assembly as Part PropertyManager): Geometry to Save:
Exterior faces (the faces seen from outside, as surface bodies), Exterior components (only the components that
can be seen from outside, as solid bodies) or All components (every shown component, one solid body each); Preserve
geometry references keeps the part linked to the assembly so it follows later changes. The part gets one body per
component, named and coloured as the component; hidden and suppressed components are left out. The assembly stays
open as it was.

FreeWorks before: an assembly's Save As offered only assembly files and export formats; a FreeCAD part could not be
made from it.

Exterior is found by looking along 14 directions (the axes and the cube corners) from points on each face: a face is
exterior when some direction from it meets nothing else; a component is exterior when one of its faces is.

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/SaveAssemblyAsPart (bool). No restart.
Hook: saveas.save_types lists the type and saveas.write hands it to save().
"""

import os

import FreeCAD as App

V = App.Vector
PARAM = "SaveAssemblyAsPart"
LABEL = "FreeCAD Part (*.FCStd)"
WRITER = "asmpart"
TYPE = (LABEL, ("FCStd",), WRITER)
MODES = ("Exterior faces", "Exterior components", "All components")
MODE_PARAM = "SaveAsPartGeometry"
PRESERVE_PARAM = "SaveAsPartPreserve"
PRESERVE_PROP = "FwAssemblyComponent"
_DIRS = [V(1, 0, 0), V(-1, 0, 0), V(0, 1, 0), V(0, -1, 0), V(0, 0, 1), V(0, 0, -1)] + \
    [V(x, y, z).normalize() for x in (1, -1) for y in (1, -1) for z in (1, -1)]

_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def _params():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks")


def enabled():
    try:
        return _params().GetBool(PARAM, False)
    except Exception:
        return False


def assembly_of(doc):
    for o in doc.Objects:
        if o.TypeId == "Assembly::AssemblyObject":
            return o
    return None


# ============================================================================= what goes in the part
def units(asm):
    """Every shown part component (the parts inside subassemblies too), with its shape where the assembly
    shows it."""
    from . import asmevaluate as ae
    from . import interferencepm as ipm
    out = []
    for c in ipm._units(asm, [], set(), False, True):
        try:
            from . import asmtools
            if asmtools._suppressed(c) or not asmtools._shown(c):
                continue
        except Exception as _fw_err:
            _fw_log("asmaspart:shown", _fw_err)
        shape = ae._shape(c)
        if shape is None or shape.isNull() or not (shape.Solids or shape.Faces):
            continue
        out.append((c, shape))
    return out


def _sample(face):
    """A point on the face (its middle in parameters, moved inside the face if that falls in a hole) and the
    outward normal there."""
    u0, u1, v0, v1 = face.ParameterRange
    for fu, fv in ((0.5, 0.5), (0.3, 0.3), (0.7, 0.7), (0.3, 0.7), (0.7, 0.3), (0.1, 0.5), (0.5, 0.1)):
        u, v = u0 + fu * (u1 - u0), v0 + fv * (v1 - v0)
        p = face.valueAt(u, v)
        if face.isInside(p, 1e-6, True):
            return p, face.normalAt(u, v)        # FreeCAD's normal already follows the face's orientation
    return face.CenterOfMass, None


def _clear(p, d, others, reach):
    """Nothing among others lies on the line from p along d."""
    import Part
    ray = Part.LineSegment(p + d * 1e-2, p + d * reach).toShape()
    for s in others:
        try:
            if not s.BoundBox.intersect(ray.BoundBox):
                continue
            if s.distToShape(ray)[0] < 1e-6:
                return False
        except Exception as _fw_err:
            _fw_log("asmaspart:ray", _fw_err)
            return False
    return True


def exterior_face(face, own, others, reach):
    p, n = _sample(face)
    # the own part blocks too (a face inside a hole or a cavity of its own part is not seen from outside)
    blockers = others + [own]
    for d in _DIRS if n is None else [n] + [d for d in _DIRS if d.dot(n) > 0.2]:
        if _clear(p, d, blockers, reach):
            return True
    return False


def exterior(items):
    """[(component, [exterior faces])] of items [(component, shape)]."""
    box = App.BoundBox()
    for _c, s in items:
        box.add(s.BoundBox)
    reach = box.DiagonalLength * 2.0 + 10.0
    out = []
    for i, (c, s) in enumerate(items):
        others = [t for j, (_d, t) in enumerate(items) if j != i]
        faces = [f for f in s.Faces if exterior_face(f, s, others, reach)]
        out.append((c, faces))
    return out


# ============================================================================= the part
def _colour(src, dst):
    try:
        sv, dv = src.ViewObject, dst.ViewObject
        if sv is None or dv is None:
            return
        for prop in ("ShapeAppearance", "ShapeColor", "Transparency"):
            if hasattr(sv, prop) and hasattr(dv, prop):
                try:
                    setattr(dv, prop, getattr(sv, prop))
                except Exception as _fw_err:
                    _fw_log("asmaspart:colour", _fw_err)
    except Exception as _fw_err:
        _fw_log("asmaspart:colour", _fw_err)


def _source_vobj(comp):
    obj = comp
    for _ in range(8):
        nxt = getattr(obj, "LinkedObject", None)
        if nxt is None or nxt is obj:
            break
        obj = nxt
    return obj


class AssemblyBody:
    """Preserve geometry references: a body that keeps reading its component's shape from the assembly."""

    def __init__(self, obj):
        obj.addProperty("App::PropertyXLink", PRESERVE_PROP, "Assembly", "The assembly component this body follows")
        obj.Proxy = self

    def execute(self, obj):
        comp = getattr(obj, PRESERVE_PROP, None)
        if comp is None:
            return
        from . import asmevaluate as ae
        shape = ae._shape(comp)
        if shape is not None and not shape.isNull():
            plc = shape.Placement
            obj.Shape = shape
            obj.Placement = plc         # a recompute puts the object's own Placement back on the shape

    def dumps(self):
        return None

    def loads(self, state):
        return None


def save(doc, path, mode="All components", preserve=False):
    """Writes the assembly of doc as a part file at path. Returns the number of bodies written."""
    from . import saveas
    saveas._require_native_target(path)
    import Part
    asm = assembly_of(doc)
    if asm is None:
        raise RuntimeError("no assembly")
    if mode not in MODES:
        mode = MODES[2]
    items = units(asm)
    if not items:
        raise RuntimeError("the assembly has no shown component with a body")
    if mode != "All components":
        outside = exterior(items)
        if mode == "Exterior components":
            keep = {c for c, faces in outside if faces}
            items = [(c, s) for c, s in items if c in keep]
    if preserve and mode != "Exterior faces" and not doc.FileName:
        raise RuntimeError("save the assembly first: the part keeps a reference to its file")
    name = os.path.splitext(os.path.basename(path))[0]
    before = App.ActiveDocument
    part = App.newDocument(name, hidden=False)
    count = 0
    try:
        part.saveAs(path)           # a link to another file is kept only by a document that has a file of its own
        used = {}
        if mode == "Exterior faces":
            for c, faces in outside:
                if not faces:
                    continue
                label = c.Label
                o = part.addObject("Part::Feature", "Surface_Body")
                o.Shape = Part.makeShell(faces) if len(faces) > 1 else faces[0].copy()
                o.Label = "%s-Surface" % label
                _colour(_source_vobj(c), o)
                count += 1
        else:
            for c, s in items:
                if preserve:
                    o = part.addObject("Part::FeaturePython", "Body")
                    AssemblyBody(o)
                    if App.GuiUp:
                        o.ViewObject.Proxy = 0
                    setattr(o, PRESERVE_PROP, c)
                    o.Shape = s
                else:
                    o = part.addObject("Part::Feature", "Body")
                    o.Shape = Part.makeCompound(s.Solids) if len(s.Solids) > 1 else (s.Solids[0].copy() if s.Solids else s.copy())
                used[c.Label] = used.get(c.Label, 0) + 1
                o.Label = c.Label if used[c.Label] == 1 else "%s-%d" % (c.Label, used[c.Label])
                _colour(_source_vobj(c), o)
                count += 1
        part.Comment = "Made from assembly %s" % doc.Label
        part.recompute()
        part.save()
    finally:
        App.closeDocument(part.Name)
        if before is not None:
            try:
                App.setActiveDocument(before.Name)
                if App.GuiUp:
                    import FreeCADGui as Gui
                    Gui.ActiveDocument = Gui.getDocument(before.Name)
            except Exception as _fw_err:
                _fw_log("asmaspart:active", _fw_err)
    return count


# ============================================================================= the PropertyManager
class Panel:
    """Save Assembly as Part: Geometry to Save and Preserve geometry references; OK writes the part."""

    def __init__(self, doc, path):
        from PySide import QtWidgets
        self.doc, self.path = doc, path
        self.written = None
        form = QtWidgets.QWidget()
        form.setObjectName("FW_SaveAsPartPM")
        form.setWindowTitle("Save Assembly as Part")
        lay = QtWidgets.QVBoxLayout(form)
        box = QtWidgets.QGroupBox("Geometry to Save")
        g = QtWidgets.QVBoxLayout(box)
        want = _params().GetString(MODE_PARAM, MODES[2])
        self.modes = {}
        for m in MODES:
            r = QtWidgets.QRadioButton(m)
            r.setObjectName("FW_SaveAsPart_" + m.replace(" ", ""))
            r.setChecked(m == want)
            r.toggled.connect(lambda on, *_: on and self._mode_changed())
            g.addWidget(r)
            self.modes[m] = r
        lay.addWidget(box)
        opt = QtWidgets.QGroupBox("Options")
        o = QtWidgets.QVBoxLayout(opt)
        self.preserve = QtWidgets.QCheckBox("Preserve geometry references")
        self.preserve.setObjectName("FW_SaveAsPartPreserve")
        self.preserve.setToolTip("The part keeps following the assembly's components")
        self.preserve.setChecked(_params().GetBool(PRESERVE_PARAM, False))
        o.addWidget(self.preserve)
        self.opt_box = opt
        lay.addWidget(opt)
        self.where = QtWidgets.QLabel(os.path.basename(path))
        self.where.setWordWrap(True)
        lay.addWidget(self.where)
        lay.addStretch(1)
        self.form = form
        self._mode_changed()

    def mode(self):
        return next((m for m, r in self.modes.items() if r.isChecked()), MODES[2])

    def _mode_changed(self):
        # Exterior faces are surfaces cut from the components: nothing to follow (the option is not shown)
        self.opt_box.setVisible(self.mode() != "Exterior faces")

    def accept(self):
        import FreeCADGui as Gui
        from PySide import QtWidgets
        mode = self.mode()
        preserve = self.preserve.isChecked() and mode != "Exterior faces"
        _params().SetString(MODE_PARAM, mode)
        _params().SetBool(PRESERVE_PARAM, self.preserve.isChecked())
        try:
            n = save(self.doc, self.path, mode, preserve)
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: Save As: %s not saved: %s\n" % (self.path, error))
            QtWidgets.QMessageBox.warning(Gui.getMainWindow(), "Save As",
                                          "%s was not saved: %s" % (os.path.basename(self.path), error))
            return False
        self.written = (self.path, n)
        App.Console.PrintMessage("FreeCAD: %s saved with %d bod%s\n" % (self.path, n, "y" if n == 1 else "ies"))
        Gui.Control.closeDialog()
        return True

    def reject(self):
        import FreeCADGui as Gui
        Gui.Control.closeDialog()
        return True

    def getStandardButtons(self):
        from PySide import QtWidgets
        return int(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)


OPEN = []          # the PropertyManager shown (kept alive while it is open)


def open_pm(doc, path):
    import FreeCADGui as Gui
    panel = Panel(doc, path)
    OPEN[:] = [panel]
    try:
        Gui.Control.closeDialog()
    except Exception as _fw_err:
        _fw_log("asmaspart:close", _fw_err)
    Gui.Control.showDialog(panel)
    return panel


def write(doc, path):
    """saveas' writer: the PropertyManager in the GUI (OK writes), else All components straight away."""
    if App.GuiUp:
        open_pm(doc, path)
        return None
    return save(doc, path)
