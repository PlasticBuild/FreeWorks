# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Replace Components PropertyManager (Tools > Component > Replace, a component's
right-click Replace Components).

Selection: Replace these component(s) (picked in the tree or graphics area), With this one (an
open document from the list, or Browse...), All instances. Options: Configuration Match name /
Manually select, Re-attach mates. OK replaces them; with Re-attach mates each mate entity that
is gone or changed kind is put on the nearest entity of the same kind on the new part (SolidWorks
matches the mate entities the same way); a mate that cannot be put back opens Mate Entities
(Replace Mate Entities) for it. Without Re-attach mates the mates of the replaced components
are suppressed."""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

import os

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtWidgets

from . import asmcore as ac

Qt = QtCore.Qt
OPEN = []


# ---------------------------------------------------------------- the work
def _kind(shape):
    if shape is None:
        return None
    if shape.ShapeType == "Face":
        return ("Face", shape.Surface.TypeId)
    if shape.ShapeType == "Edge":
        return ("Edge", shape.Curve.TypeId)
    if shape.ShapeType == "Vertex":
        return ("Vertex", None)
    return (shape.ShapeType, None)


def _where(shape):
    try:
        return App.Vector(shape.CenterOfMass)
    except Exception:
        try:
            return App.Vector(shape.Point)
        except Exception:
            return shape.BoundBox.Center


def _dir(shape):
    """A plane's normal or an axis's direction (None for other entities)."""
    try:
        if shape.ShapeType == "Face":
            surf = shape.Surface
            if "Plane" in surf.TypeId:
                u0, u1, v0, v1 = shape.ParameterRange
                return App.Vector(shape.normalAt((u0 + u1) / 2.0, (v0 + v1) / 2.0))
            if hasattr(surf, "Axis"):
                return App.Vector(surf.Axis)
        if shape.ShapeType == "Edge" and hasattr(shape.Curve, "Direction"):
            return App.Vector(shape.Curve.Direction)
        if shape.ShapeType == "Edge" and hasattr(shape.Curve, "Axis"):
            return App.Vector(shape.Curve.Axis)
    except Exception as _fw_err:
        _fw_log("asmreplacecomp.py:74", _fw_err)
    return None


def _same_way(a, b, axis):
    """Planes face the same way; axes and lines are parallel (either way)."""
    if a is None or b is None:
        return True
    d = a.normalize().dot(App.Vector(b).normalize())
    return abs(d) > 0.99 if axis else d > 0.99


# replcfg-050: Configuration Match name / Manually select per instance, as SolidWorks does: each replaced component
# shows the new part's configuration of the same name as the one IT showed (Match name; the new part's active one
# when it has none), or the one picked (Manually select), on that instance only (asmcfginst), without switching the
# new part's own active configuration. (Mod/FreeWorks bool "ReplaceConfigPerInstance" off: the old way, where the new
# part's file was switched instead, for all its components, and the one that was replaced showed another configuration
# than the one picked.)
CFG_PARAM = "ReplaceConfigPerInstance"


def cfg_per_instance():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(CFG_PARAM, True)
    except Exception:
        return False


def _instance_configs(comps):
    """{component: the configuration it shows} (asmcfginst), before it is replaced."""
    out = {}
    try:
        from . import asmcfginst
        for c in comps:
            try:
                out[c] = asmcfginst.configuration(c)
            except Exception as _fw_err:
                _fw_log("asmreplacecomp.py:instcfg", _fw_err)
    except Exception as _fw_err:
        _fw_log("asmreplacecomp.py:instcfg", _fw_err)
    return out


def _apply_instance_configs(comps, target, before, configuration=None):
    """Each replaced component shows its configuration of the new part; returns {component: name shown}."""
    from . import asmcfginst
    have = set(configurations(target.Document) or [])
    shown = {}
    for c in comps:
        name = configuration if configuration else before.get(c)
        if name and name in have:
            asmcfginst.set_configuration(c, name, recompute=False)
        try:
            shown[c] = asmcfginst.configuration(c)
        except Exception:
            shown[c] = None
    return shown


MATEREF_PARAM = "ReplaceByMateReferences"     # SolidWorks: re-attach through matching mate reference names (off by default)


def materef_on():
    try:
        from . import paths
        return paths.params().GetBool(MATEREF_PARAM, False)
    except Exception:
        return False


def _ref_role(comp, sub):
    """(mate reference name, row) when the component's element sub is an entity of one of its
    part's mate references, else None."""
    try:
        from . import asmrefgeom
        for name, rows in asmrefgeom.component_refs(comp).items():
            for k, (element, _t, _a) in enumerate(rows):
                if element == sub:
                    return name, k
    except Exception as _fw_err:
        _fw_log("asmreplacecomp.py:ref-role", _fw_err)
    return None


def _ref_element(comp, role):
    """The new part's element for (mate reference name, row), else None."""
    try:
        from . import asmrefgeom
        rows = asmrefgeom.component_refs(comp).get(role[0]) or []
        return rows[role[1]][0] if role[1] < len(rows) else None
    except Exception as _fw_err:
        _fw_log("asmreplacecomp.py:ref-element", _fw_err)
        return None


def remember(asm, comps):
    """{(mate name, index): (kind, where)} of the mate entities on the components to replace."""
    from . import asmdatumpick, asmtrail
    out = {}
    roles = materef_on()
    for j in ac.mates(asm):
        for i, prop in enumerate(("Reference1", "Reference2")):
            ref = getattr(j, prop, None)
            if not ref or ref[0] not in comps:
                continue
            sub = ref[1][0] if ref[1] else ""
            s = ac.element(ref[0], sub) if sub else None
            if s is not None:
                out[(j.Name, i)] = (_kind(s), _where(s), _dir(s), _ref_role(ref[0], sub) if roles else None,
                                    asmtrail.carry(j, prop), asmdatumpick.describe(ref[0], sub))
    return out


def _several(comp):
    """The Part container a component shows, when it is one: its elements are named by the body they are on."""
    target = comp.getLinkedObject(True) if comp.TypeId == "App::Link" else comp
    return target if target is not None and target.TypeId == "App::Part" else None


def _elements(comp, kind, path=""):
    """path: "Kid.", the part in a sub-assembly the mate was on"""
    from . import asmtrail

    def names(obj, path):
        if obj is not None and obj.TypeId == "App::Part":
            for sub in obj.getSubObjects():
                yield from names(obj.getSubObject(sub, retType=1), path + sub)
        else:
            shape = getattr(obj, "Shape", None)
            items = {"Face": "Faces", "Edge": "Edges", "Vertex": "Vertexes"}.get(kind[0])
            for n in range(len(getattr(shape, items)) if shape is not None and items else 0):
                yield "%s%s%d" % (path, kind[0], n + 1)
    if _several(comp) is not None:
        path = ""
    if ac.is_subassembly(comp) and not path:        # it was a part: any part in the sub-assembly can have it
        paths = list(_parts_in(comp))
    else:
        paths = [path]
    for path in paths:
        root = asmtrail.leaf(comp, path + "Face1")[0] if path else _several(comp) or comp
        for sub in names(root, path):
            s = ac.element(comp, sub)
            if s is not None and _kind(s) == kind:
                yield sub, s


def _parts_in(comp, path=""):
    """"Kid." or "Sub.Kid." of every part in a sub-assembly's component."""
    for kid in ac.sub_components(comp):
        if ac.is_subassembly(kid):
            yield from _parts_in(kid, path + kid.Name + ".")
        else:
            yield path + kid.Name + "."


def match(comp, kind, where, way=None, path=""):
    """The entity of the new part the mate goes back on: the same kind, facing the same way (a
    plane) or parallel (an axis), nearest the old one. None when there is none: the mate is lost
    and Mated Entities asks for it, as SolidWorks does."""
    best = None
    axis = not (kind[0] == "Face" and "Plane" in str(kind[1]))
    for sub, s in _elements(comp, kind, path):
        if not _same_way(way, _dir(s), axis):
            continue
        d = (_where(s) - where).Length
        if best is None or d < best[0]:
            best = (d, sub)
    return best[1] if best else None


guessed = []        # the mates the last Replace put on the nearest entity, not known to be the same one


def reattach(asm, before):
    """Each remembered mate entity that is gone or changed kind is put on its match (before the
    mates are recomputed, so none looks for an element that is gone). Returns the mates that could
    not be put back (they are left suppressed for Mate Entities).
    0.5.5: another version of the same part (saved under a new name and changed) tells by its history which entity
    is the one the mate was on, wherever it is now; the nearest one was often another (a longer plate's end face: a
    pocket's wall). Where only the nearest can be offered, the mate is listed in guessed, to be checked."""
    from . import asmdatumpick, asmtrail
    lost = []
    del guessed[:]
    joints = {j.Name: j for j in ac.mates(asm)}
    for (name, i), (kind, where, *more) in before.items():
        way = more[0] if more else None
        role = more[1] if len(more) > 1 else None
        j = joints.get(name)
        if j is None:
            continue
        prop = ("Reference1", "Reference2")[i]
        ref = getattr(j, prop)
        comp, sub = ref[0], (ref[1][0] if ref[1] else "")
        try:
            s = ac.element(comp, sub) if sub else None
        except Exception:
            s = None
        new = _ref_element(comp, role) if role else None      # the new part's mate reference of that name
        if new is not None:
            if new != sub:
                setattr(j, prop, (comp, [new, new]))
            continue
        datum = more[3] if len(more) > 3 else None
        if datum is not None:       # a reference plane, axis or point: the one of that name, never a face that is near
            told = asmdatumpick.same_in(comp, sub, datum) or "gone"
            told = [told, told] if told != "gone" else told
        else:
            told = asmtrail.on_version(more[2], comp) if len(more) > 2 else None
        if told not in (None, "gone"):
            if told != [str(x) for x in ref[1]]:
                setattr(j, prop, (comp, told))
            continue
        if told is None and s is not None and _kind(s) == kind and (_where(s) - where).Length < 1e-6 \
                and _same_way(way, _dir(s), kind[0] != "Face" or "Plane" not in str(kind[1])) \
                and ("." not in sub or _several(comp) or ac.is_subassembly(comp)):
            continue
        path = asmtrail.split(sub)[0] if ac.is_subassembly(comp) else ""
        if path and path.split(".")[0] not in [k.Name for k in ac.sub_components(comp)]:
            path = ""           # that component went with the old subassembly: any part of the new one can have it
        new = match(comp, kind, where, way, path) if told is None else None
        if new is None:
            lost.append(j)
            if hasattr(j, "Suppressed"):
                j.Suppressed = True
            # the old entity's name kept for Mated Entities; the reference itself no longer names an
            # element the new part lacks (FreeCAD's joint would fail on every rebuild)
            if "FwLostEntity" not in j.PropertiesList:
                j.addProperty("App::PropertyString", "FwLostEntity", "FreeCAD", "The mate entity lost in Replace Components")
                j.setEditorMode("FwLostEntity", 2)
            j.FwLostEntity = "%d:%s" % (i, sub)
            setattr(j, prop, (comp, ["", ""]))
            continue
        if (_where(ac.element(comp, new)) - where).Length > 1e-6:
            guessed.append(j)
        if new != sub:
            setattr(j, prop, (comp, [new, new]))
    return lost


def _mates_of(asm, comps):
    out = []
    for j in ac.mates(asm):
        for prop in ("Reference1", "Reference2"):
            ref = getattr(j, prop, None)
            if ref and ref[0] in comps and j not in out:
                out.append(j)
    return out


def set_configuration(target, name):
    """The new part shows the configuration name (if it has it)."""
    try:
        from . import configmanager
        t = configmanager.table(target.Document)
        if t is not None and name in t.names():
            configmanager.show(t, name)
            return True
    except Exception as error:
        App.Console.PrintLog("FreeCAD: Replace configuration: %s\n" % error)
    return False


def configurations(doc):
    from . import fileprops
    return fileprops.configurations(doc)


def active_configuration(doc):
    from . import fileprops
    try:
        return fileprops.active_configuration(doc)
    except Exception as _fw_err:
        _fw_log("asmreplacecomp.py:199", _fw_err)
        return "Default"


def _pattern_instances(asm, seeds):
    """rv32: the component pattern instances of these seeds that show the seed's part: they follow
    the seed's part when it is replaced, as SolidWorks' pattern instances do (an opposite-hand
    mirror copy, a part of its own, is left alone)."""
    out = []
    try:
        from . import asmcfginst, asmcpattern as cp
        copies, found = [link for feat in cp.patterns(asm) for link in cp.instances(feat)], True
        while found:                # and the copies of a pattern that was made on such a copy
            found = [link for link in copies if link not in seeds and link not in out
                     and (getattr(link, cp.SEED_PROP, None) in seeds or getattr(link, cp.SEED_PROP, None) in out)
                     and asmcfginst.source(link) is asmcfginst.source(getattr(link, cp.SEED_PROP))]
            out += found
    except Exception as _fw_err:
        _fw_log("asmreplacecomp.py:pattern instances", _fw_err)
    return out


def _flexible_frame(comp):
    """Where the file's origin of a flexible subassembly is now: its fixed component tells, or else its first."""
    source = comp.LinkedObject
    pairs = ac.pair(ac.sub_components(comp), ac.components(source))
    fixed = ac.grounded(source)
    pairs.sort(key=lambda p: p[1] not in fixed)
    for mine, its in pairs:
        return comp.Placement.multiply(mine.Placement).multiply(its.Placement.inverse())
    return App.Placement(comp.Placement)


def _other_subassembly(comp, target):
    """The subassembly comp shows the assembly target. FreeCAD makes this assembly's own components of it at the next
    rebuild: now, so that a mate on one that is gone is not taken for a good one. A flexible one keeps its place in
    them, and all of them lay on each other at the origin."""
    from . import asmreorg
    frame = _flexible_frame(comp) if ac.is_flexible(comp) else None
    comp.LinkedObject = target
    with ac._frames_only():
        comp.recompute()
        if frame is not None:
            asmreorg._place_kids(None, comp, frame, ac.components(target))


def replace(asm, comps, target, all_instances=False, reattach_mates=True, configuration=None):
    """Replace these component(s) with this one. Returns (replaced, mates not put back)."""
    from . import asmcomp, asmreplacekind
    todo = []
    for c in comps:
        for x in (asmcomp.instances(asm, c) if all_instances else [c]):
            if x not in todo:
                todo.append(x)
    before = remember(asm, todo)
    old_config = None
    if todo:
        try:
            old_config = active_configuration(todo[0].LinkedObject.Document)
        except Exception:
            old_config = None
    from . import asmrefopts
    rename = asmrefopts.on(asmrefopts.REPLACE_NAMES)    # Update component names when documents are replaced
    todo += _pattern_instances(asm, todo)
    per_instance = cfg_per_instance()
    inst_cfgs = _instance_configs(todo) if per_instance else {}
    for n, c in enumerate(todo):
        if per_instance:
            try:
                from . import asmcfginst
                if asmcfginst.is_copy(c):
                    asmcfginst._revert(c)       # links the old part itself again before it takes the new one
            except Exception as _fw_err:
                _fw_log("asmreplacecomp.py:revert", _fw_err)
        if asmreplacekind.other_kind(c, target):        # 0.5.5: a sub-assembly by a part, or the other way round
            config = inst_cfgs.pop(c, None)
            c = todo[n] = asmreplacekind.instead(asm, c, target)
            if config:
                inst_cfgs[c] = config
        elif ac.is_subassembly(c):
            _other_subassembly(c, target)
        else:
            c.LinkedObject = target
        if per_instance and getattr(c, "LinkCopyOnChangeSource", None) not in (None, target):
            try:
                c.LinkCopyOnChangeSource = None     # the old part's copy source would come back with a configuration
            except Exception as _fw_err:
                _fw_log("asmreplacecomp.py:copysource", _fw_err)
        if rename:
            # asmpkg352: SolidWorks numbers the replacement as a new instance of the new part: Plate<1>
            # replaced by Bracket, with Bracket<1> and <2> there, is Bracket<3> (the old number gave
            # "Bracket<1>001")
            base, _, inst = c.Label.rpartition("<")
            c.Label = "FwReplacing"
            c.Label = ac._instance(asm, ac.part_name(c)) if base else ac.part_name(c)
    want = configuration if configuration else old_config        # Manually select / Match name
    if per_instance:
        _apply_instance_configs(todo, target, inst_cfgs, configuration)
    elif want:
        set_configuration(target, want)
    lost = []
    del guessed[:]
    if reattach_mates:
        lost = reattach(asm, before)
    else:
        for j in _mates_of(asm, todo):
            if hasattr(j, "Suppressed"):
                j.Suppressed = True
    asm.Document.recompute()
    if not ac.solve(asm):
        from . import asmrebuild
        asmrebuild.settle(asm)      # it doesn't fit between the others: its mate shows the error, as after a Rebuild
    asm.Document.recompute()
    return todo, lost


# ---------------------------------------------------------------- the PM
def _whole(doc):
    """What a file stands for as a component: its assembly (it can hold parts of its own), else its part."""
    return ac.assembly_of(doc) or ac.part_object(doc)


def _part_docs(asm):
    """The open files that can take a component's place: parts, and assemblies that do not hold this one."""
    from . import asmhealth
    out = []
    for d in App.listDocuments().values():
        target = None if d is asm.Document else _whole(d)
        if target is not None and not asmhealth.would_circle(asm, target):
            out.append(d)
    return out


def circular(asm, target):
    """True, and said so, for a document that is this assembly or has it inside: it cannot be a component of it."""
    from . import asmhealth
    if not asmhealth.would_circle(asm, target):
        return False
    asmhealth._message("Replace", "The component cannot be replaced: it would create a circular reference "
                                  "(an assembly cannot contain itself).")
    return True


class ReplacePanel:
    def __init__(self, asm, comps=None):
        from . import asmpm
        OPEN.append(self)
        self.asm = asm
        self.doc = asm.Document
        self.target = None
        self.comps = list(comps or [])
        sel, lay = asmpm._box("Selection", "Replace", "ASSEMBLIES_REPLACE_COMPONENTS")
        lay.addWidget(QtWidgets.QLabel("Replace these component(s):"))
        self.these = QtWidgets.QListWidget()
        self.these.setObjectName("FW_ReplaceThese")
        self.these.setStyleSheet(asmpm.PICK_STYLE)
        self.these.setFixedHeight(asmpm._rows(self.these, 3))
        lay.addWidget(self.these)
        lay.addWidget(QtWidgets.QLabel("With this one:"))
        self.with_list = QtWidgets.QListWidget()
        self.with_list.setObjectName("FW_ReplaceWith")
        self.with_list.setFixedHeight(asmpm._rows(self.with_list, 4))
        self.with_list.currentItemChanged.connect(self._with_changed)
        lay.addWidget(self.with_list)
        self.browse = QtWidgets.QPushButton("Browse...")
        self.browse.setObjectName("FW_ReplaceBrowse")
        self.browse.clicked.connect(self._browse)
        lay.addWidget(self.browse, 0, Qt.AlignLeft)
        self.all = QtWidgets.QCheckBox("All instances")
        self.all.setObjectName("FW_ReplaceAllInstances")
        lay.addWidget(self.all)

        opts, lay = asmpm._box("Options")
        lay.addWidget(QtWidgets.QLabel("Configuration:"))
        self.match_name = QtWidgets.QRadioButton("Match name")
        self.match_name.setObjectName("FW_ReplaceMatchName")
        self.match_name.setChecked(True)
        self.manual = QtWidgets.QRadioButton("Manually select")
        self.manual.setObjectName("FW_ReplaceManual")
        self.config = QtWidgets.QComboBox()
        self.config.setObjectName("FW_ReplaceConfiguration")
        from .asmpattern import _takes_over
        _takes_over(self.config, self.manual, True)       # choosing a configuration picks Manually select
        for w in (self.match_name, self.manual, self.config):
            lay.addWidget(w)
        self.reattach = QtWidgets.QCheckBox("Re-attach mates")
        self.reattach.setObjectName("FW_ReplaceReattach")
        self.reattach.setChecked(True)
        lay.addWidget(self.reattach)
        self.form = [sel, opts]
        self._fill_docs()
        self._show_comps()
        Gui.Selection.addObserver(self, 0)
        if not self.comps:
            QtCore.QTimer.singleShot(0, self._from_selection)

    # selection
    def _from_selection(self):
        comps = []
        comp_set = ac.components(self.asm)
        for sel in Gui.Selection.getSelectionEx("", 0):
            subs = sel.SubElementNames or [""]
            for sub in subs:
                comp = None
                if sub:
                    ref = ac.reference(self.asm, sel.Object, sub)
                    comp = ref[0] if ref else None
                elif sel.Object in comp_set:
                    comp = sel.Object
                if comp is not None and comp not in comps:
                    comps.append(comp)
        if comps:
            self.comps = comps
            self._show_comps()

    def _show_comps(self):
        self.these.clear()
        for c in self.comps:
            self.these.addItem(c.Label)

    def addSelection(self, *a):
        QtCore.QTimer.singleShot(0, self._from_selection)

    def removeSelection(self, *a):
        pass

    def clearSelection(self, *a):
        pass

    # with this one
    def _fill_docs(self):
        self.with_list.clear()
        self.docs = _part_docs(self.asm)
        for d in self.docs:
            item = QtWidgets.QListWidgetItem(d.Label)
            item.setData(Qt.UserRole, d.Name)
            self.with_list.addItem(item)

    def _with_changed(self, item, _prev=None):
        if item is None:
            return
        d = App.getDocument(item.data(Qt.UserRole))
        self.set_target(_whole(d))

    def set_target(self, target):
        self.target = target
        self.config.clear()
        if target is not None:
            self.config.addItems(configurations(target.Document))
            for i in range(self.with_list.count()):
                it = self.with_list.item(i)
                if it.data(Qt.UserRole) == target.Document.Name and self.with_list.currentRow() != i:
                    self.with_list.blockSignals(True)
                    self.with_list.setCurrentRow(i)
                    self.with_list.blockSignals(False)

    def open_file(self, path):
        doc = None
        for d in App.listDocuments().values():
            if os.path.normcase(d.FileName or "") == os.path.normcase(path):
                doc = d
        doc = doc or App.openDocument(path)
        try:
            Gui.setActiveDocument(self.doc.Name)
            App.setActiveDocument(self.doc.Name)
        except Exception as _fw_err:
            _fw_log("asmreplacecomp.py:373", _fw_err)
        self._fill_docs()
        self.set_target(_whole(doc))
        return self.target

    def _browse(self):
        from . import asmcomp
        path, _ = QtWidgets.QFileDialog.getOpenFileName(Gui.getMainWindow(), "Open", asmcomp.browse_folder(self.doc),
                                                        "FreeCAD (*.FCStd)")
        if path:
            self.open_file(path)

    # OK
    def accept(self):
        if not self.comps or self.target is None:
            QtWidgets.QMessageBox.information(Gui.getMainWindow(), "Replace",
                                              "Select the component(s) to replace and the one to replace them with.")
            return False
        if circular(self.asm, self.target):
            return False
        config = self.config.currentText() if self.manual.isChecked() else None
        self.doc.openTransaction("Replace Components")
        try:
            self.replaced, self.lost = replace(self.asm, self.comps, self.target, self.all.isChecked(),
                                               self.reattach.isChecked(), config)
        except Exception:
            self.doc.abortTransaction()     # nothing half replaced: the old component is back
            raise
        self.doc.commitTransaction()
        check = [j for j in guessed if j not in self.lost] if self.reattach.isChecked() else []
        self._close()
        if self.lost or check:
            # SolidWorks opens Mated Entities: every mate of the replaced parts, the lost ones marked
            from . import asmreplace
            QtCore.QTimer.singleShot(0, lambda: asmreplace.mated_entities(self.asm, list(self.replaced), list(self.lost), check))
        return True

    def reject(self):
        self._close()
        return True

    def _close(self):
        try:
            Gui.Selection.removeObserver(self)
        except Exception as _fw_err:
            _fw_log("asmreplacecomp.py:411", _fw_err)
        if self in OPEN:
            OPEN.remove(self)
        Gui.Control.closeDialog()

    def getStandardButtons(self):
        return QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel


def start(comp=None):
    asm = ac.assembly_of(comp.Document if comp is not None else App.ActiveDocument)
    if asm is None:
        return None
    if Gui.Control.activeDialog():
        Gui.Control.closeDialog()
    panel = ReplacePanel(asm, [comp] if comp is not None else None)
    Gui.Control.showDialog(panel)
    return panel
