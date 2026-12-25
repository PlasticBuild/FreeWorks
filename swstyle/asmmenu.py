# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' right-click menus in an assembly.

A component row (or a pick on a component in the graphics area) gets the context toolbar Edit Part,
Hide/Show Components, Change Transparency, Isolate, Open Part, Fix/Float, View Mates and Component
Properties, and the "Component (Pin<1>)" menu with the same commands and Delete. A mate row gets
Edit Feature, Suppress/Unsuppress, Flip Mate Alignment and Delete under "Mate (Coincident1)". The
Mates folder gets the folder menu (no Delete of the folder), the top row the "Assembly (name)"
menu. The rest of each menu (Comment, Go To, Rename, Hide/Show Tree Items, Collapse Items...) is
fmmenu's, as for a part.

Hooks fmmenu (tree menus), fmtree._object (a mate row shows "Concentric1 (Plate<1>,Pin<1>)" but
is labelled Concentric1) and contextbar.entries_for_selection (the graphics area).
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

from . import viewpixel
import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtGui, QtWidgets

from . import asmcore as ac
from . import linkmat     # FreeCAD 26.3: a link's ShapeMaterial is ShapeAppearance

TRANSPARENT_PROP = "FwTransparent"
TRANSPARENCY = 0.75      # SolidWorks' Change Transparency
SUPPRESS_PROP = "FwUserSuppressed"   # a mate suppressed from its menu (FreeCAD's Suppressed also marks errors)


# ----------------------------------------------------------------------------- what a row is
def assembly_of(obj):
    doc = getattr(obj, "Document", None)
    return ac.assembly_of(doc) if doc is not None else None


def is_component(obj):
    asm = assembly_of(obj) if obj is not None and not isinstance(obj, App.Document) else None
    return asm is not None and obj in ac.components(asm)


def is_mate(obj):
    """A mate row: FreeCAD's joints and FreeWorks' own range and slot mates (not their hidden
    joints)."""
    if getattr(obj, ac.PART_OF_PROP, ""):
        return False
    return (hasattr(obj, "JointType") and hasattr(obj, "Reference1")) or getattr(obj, ac.MATE_PROP, "") in ac.VIRTUAL


def kind(target):
    if target is None or isinstance(target, App.Document) or not hasattr(target, "TypeId"):
        return None
    if target.TypeId == "Assembly::AssemblyObject":
        return "assembly"
    if target.TypeId == "Assembly::JointGroup":
        return "matesfolder"
    from . import asmfolder
    if asmfolder.is_folder(target) or asmfolder.is_component_folder(target):
        return "matefolder_sub"
    if is_mate(target):
        return "mate"
    if is_component(target):
        return "component"
    from . import asmexpanim
    if asmexpanim.is_view(target):
        return "explodedview"
    from . import asmexplode
    if asmexplode.view_of_step(target) is not None:
        return "explodestep"
    if target.TypeId == "Assembly::ViewGroup":
        return "viewgroup"          # FreeCAD's Exploded_Views folder: SW keeps views in the ConfigurationManager
    if getattr(target, "ObjectToGround", None) is not None:
        return "fixedrow"           # FreeCAD's grounded joint: in SW, Fix is a component state, not a row
    return None


TREE_ONLY = ("GoTo", "Collapse", "Rename", "TreeItems", "Customize")


def _tree_only(items):
    return [i for i in items if i[0] in TREE_ONLY or (i[0] == "-" and i[1] is None) or (i[0] is None and i[1] is None)]


def mates_of(comp):
    # (a virtual subassembly is in the same file: its components have their mates in it, not in the top assembly)
    asm = next((o for o in comp.InList if o.TypeId == "Assembly::AssemblyObject"), None) or assembly_of(comp)
    out = []
    for j in ac.mates(asm) if asm is not None else []:
        refs = [getattr(j, p, None) for p in ("Reference1", "Reference2")]
        if any(r and r[0] is comp for r in refs):
            out.append(j)
    return out


def path_of(comp):
    """(assembly, "Component002.Component003.") as a pick names the component; a part inside a subassembly goes through
    the subassembly."""
    from . import asmrestructure
    path, last, up = comp.Name + ".", comp, asmrestructure.holder(comp)
    while up is not None:
        path, last, up = up.Name + "." + path, up, asmrestructure.holder(up)
    return assembly_of(last), path


def all_mates_of(comp):
    """mates_of, for a part inside a subassembly with the mates that hold it there."""
    inner = inner_source(comp)
    return mates_of(comp) + (mates_of(inner[1]) if inner is not None else [])


def _select(comp):
    asm, path = path_of(comp)
    Gui.Selection.clearSelection()
    Gui.Selection.addSelection(comp.Document.Name, asm.Name, path)


def _run(comp, command):
    _select(comp)
    Gui.runCommand(command, 0)


def _refresh():
    try:
        from . import asmui
        asmui.refresh()
    except Exception as _fw_err:
        _fw_log("asmmenu.py:117", _fw_err)


# ----------------------------------------------------------------------------- component commands
def edit_part(comp):
    _run(comp, "SWStyle_EditComponent")


def shown(comp):
    return comp.ViewObject is not None and bool(comp.ViewObject.Visibility)


def one_step(doc, on, run):
    """Hide or Show as one Undo step. While a page or a list of components has its own step open it is part of that."""
    if doc.HasPendingTransaction:
        run()
    else:
        _in_transaction(doc, "Show Components" if on else "Hide Components", run)


def hide_show(comp):
    on = not shown(comp)
    one_step(comp.Document, on, lambda: setattr(comp.ViewObject, "Visibility", on))


def transparent(comp):
    return bool(getattr(comp, TRANSPARENT_PROP, False))


def change_transparency(comp):
    """SolidWorks' Change Transparency: the component turns see-through, or solid again. The
    component's material is overridden (never the link's own Transparency)."""
    vobj = comp.ViewObject
    if TRANSPARENT_PROP not in comp.PropertiesList:
        comp.addProperty("App::PropertyBool", TRANSPARENT_PROP, "FreeCAD", "Change Transparency")
        comp.setPropertyStatus(TRANSPARENT_PROP, "Hidden")
    on = not transparent(comp)
    setattr(comp, TRANSPARENT_PROP, on)
    if on:
        source = getattr(getattr(comp, "LinkedObject", None), "ViewObject", None)
        colour = tuple((getattr(source, "ShapeColor", None) or (0.8, 0.8, 0.8))[:3])
        material = App.Material()
        material.DiffuseColor = colour
        material.Transparency = TRANSPARENCY
        linkmat.put(vobj, material)
        vobj.OverrideMaterial = True
    else:
        vobj.OverrideMaterial = False
    try:
        from . import asmappearance
        if asmappearance.own(comp) is not None:
            asmappearance.paint(comp)       # its own colour stays (see-through or not)
    except Exception as _fw_err:
        _fw_log("asmmenu.py:161", _fw_err)


def isolate(comp):
    """Only the picked components show until Exit Isolate: SolidWorks' Isolate toolbar with
    Visibility of Removed Components and Save as Display State."""
    from . import asmisolate
    return asmisolate.isolate(_picked_or(comp))


def _isolate_bodies(comp):
    """Only this component shows until Exit Isolate (the look's Isolate bar)."""
    from . import displayextras
    iso = displayextras.ISOLATE
    if iso.on:
        iso.exit()
    asm = assembly_of(comp)
    saved = []
    for other in ac.components(asm):
        if other is not comp and other.ViewObject is not None:
            saved.append((other.Name, other.ViewObject.Visibility))
            other.ViewObject.Visibility = False
    if not shown(comp):
        saved.append((comp.Name, False))
        comp.ViewObject.Visibility = True
    iso.saved = (comp.Document.Name, saved)
    iso._show_bar()


def _part_object(comp):
    """The part a component stands for. An instance in another configuration links its own copy
    (copy-on-change, kept in the assembly's file): the part is the copy's source (GitHub #5)."""
    if comp.TypeId == "App::Link":
        try:
            from . import asmcfginst
            if asmcfginst.is_copy(comp):
                src = asmcfginst.source(comp)
                if src is not None:
                    return src
        except Exception as _fw_err:
            _fw_log("asmmenu.py:part object", _fw_err)
        from . import asmfeature
        return asmfeature.linked(comp)
    return comp.LinkedObject if ac.is_subassembly(comp) else comp


def part_document(comp):
    target = _part_object(comp)
    doc = getattr(target, "Document", None)
    return doc if doc is not None and doc is not comp.Document else None


def open_part(comp):
    """The component's part in its own window, as SolidWorks' Open Part."""
    from . import asmcomp
    if asmcomp.is_virtual_sub(comp):
        # a virtual subassembly lives in this assembly's file: a window that mirrors it, its
        # edits written back (asmvirtualwin)
        from . import asmvirtualwin
        return asmvirtualwin.open_virtual(comp) is not None
    doc = part_document(comp)
    if doc is None:
        return False
    if getattr(doc, "Partial", False):
        try:
            doc = asmcomp.load_full_component(comp, doc)
        except Exception as error:
            asmcomp._tell("Open Part", str(error))
            return False
    gdoc = Gui.getDocument(doc.Name)
    if gdoc is None:
        return False
    Gui.setActiveDocument(doc.Name)
    if not gdoc.mdiViewsOfType("Gui::View3DInventor"):
        try:            # a part opened only for the assembly, or made without a window (Form New Subassembly)
            gdoc.createView("Gui::View3DInventor")
        except Exception:
            Gui.runCommand("Std_ViewCreate", 0)
        Gui.setActiveDocument(doc.Name)
    return True


def inner_source(comp):
    """A part inside a subassembly, picked from the top assembly (the subassembly's copy of its
    component): (the subassembly's own assembly, its component), else None. SolidWorks' Fix / Float
    and Delete on it change the subassembly."""
    try:
        if getattr(comp, "TypeId", "") != "App::Link":
            return None
        if not any(ac.is_subassembly(o) for o in comp.InList):
            return None
        from . import asmsubcut
        src = asmsubcut.component(comp)
        if src is None or src.Document is comp.Document or getattr(src, "TypeId", "") not in ("App::Link", "Assembly::AssemblyLink"):
            return None
        asm = assembly_of(src)
        if asm is None or src not in ac.components(asm):
            return None
        return asm, src
    except Exception as _fw_err:
        _fw_log("asmmenu.py:inner source", _fw_err)
        return None


def _after_inner(sub_doc, top_doc):
    """The subassembly changed: rebuilt, and the top assembly with it."""
    try:
        sub_doc.recompute()
        if top_doc is not None and top_doc is not sub_doc:
            for o in top_doc.Objects:
                if ac.is_subassembly(o):
                    o.touch()
                    o.recompute()       # its copies of the parts follow (the document's recompute left it touched)
            top_doc.recompute()
    except Exception as _fw_err:
        _fw_log("asmmenu.py:after inner", _fw_err)


def fix_float(comp):
    inner = inner_source(comp)
    if inner is not None:
        asm, src = inner
        doc = src.Document
        fixed = src in ac.grounded(asm)
        name = "Float" if fixed else "Fix"
        from . import asmsteps
        with asmsteps.along(assembly_of(comp), asm, name):
            doc.openTransaction(name)
            try:
                (ac.float_ if fixed else ac.fix)(asm, src)
                ac.solve(asm)
            finally:
                doc.commitTransaction()
            _after_inner(doc, comp.Document)
        _refresh()
        return
    asm = assembly_of(comp)
    _run(comp, "SWStyle_FloatComponent" if comp in ac.grounded(asm) else "SWStyle_FixComponent")


def _confirm_class():
    from . import confirmdelete as cd

    class ComponentConfirmDelete(cd.ConfirmDelete):
        """SolidWorks' Confirm Delete for an assembly: "Delete the following item?" the component
        (or mate), "And all dependent items:" its mates, which go with it."""

        def __init__(self, item, many, parent=None):
            self.mates = mates_of(item) if is_component(item) else []
            self.what = "Component" if is_component(item) else "Mate"
            super().__init__(item, many, parent)
            self.name.setText("%s ( %s )" % (item.Label, self.what))
            self.children, self.absorbed = [(j, item) for j in self.mates], []
            self.absorbed_box.setChecked(False)
            self.absorbed_box.setEnabled(False)
            self.child_box.setChecked(bool(self.mates))     # a component's mates always go with it
            self.child_box.setEnabled(False)
            self.advanced.setEnabled(False)
            self.fill()

        def fill(self, *args):
            self.list.clear()
            for j, _c in getattr(self, "children", []) if hasattr(self, "mates") else []:
                self.list.addTopLevelItem(QtWidgets.QTreeWidgetItem(["%s ( Mate )" % j.Label]))

        def done_with(self, answer):
            self.answer = answer
            if answer != self.CANCEL and self.again.isChecked():
                cd.params().SetBool("FeatureAsk", False)
            self.accept() if answer != self.CANCEL else self.reject()

    return ComponentConfirmDelete


def confirm_delete(items):
    """Delete (the key, Edit > Delete, the right-click Delete) on components and mates: SolidWorks'
    Confirm Delete for each (Yes, Yes to All, No, Cancel), unless Don't show again was ticked.
    Returns the names of the items deleted."""
    from . import confirmdelete as cd
    dialog_class = _confirm_class()
    ask = cd.params().GetBool("FeatureAsk", True)
    picked = []
    for i, item in enumerate(items):
        if ask:
            dlg = dialog_class(item, len(items) - i > 1)
            dlg.exec()
            if dlg.answer == dlg.CANCEL:
                break
            if dlg.answer == dlg.NO:
                continue
            if dlg.answer == dlg.YES_ALL:
                ask = False
        picked.append(item)
    if not picked:
        return []
    doc = picked[0].Document
    asm = assembly_of(picked[0])
    names = [(item.Name, is_component(item)) for item in picked]
    done = []
    doc.openTransaction("Delete")        # one Undo for all of them, as SolidWorks
    try:
        for name, comp in names:
            item = doc.getObject(name)
            if item is None:
                continue        # a mate already gone with its component
            if comp:
                _remove_component(asm, item)
            else:
                doc.removeObject(name)
            done.append(name)
        ac.solve(asm)
    finally:
        doc.commitTransaction()
    _refresh()
    return done


def assembly_picks():
    """The picked components and mates (whole objects) of the assembly being edited, or None
    when the pick holds anything else (then the part's or FreeCAD's own Delete runs)."""
    out = []
    for sel in Gui.Selection.getSelectionEx("", 0):
        subs = [s for s in sel.SubElementNames if s] or [""]
        for s in subs:
            if s and s.split(".")[-1]:
                return None             # a face, edge or vertex
            obj = sel.Object
            for part in [x for x in s.split(".") if x]:
                found = obj.Document.getObject(part)
                if found is None:
                    return None
                obj = found
            if not (is_component(obj) or is_mate(obj)):
                return None
            if obj not in out:
                out.append(obj)
    return out or None


T_UNDO_THERE = "Deleted from %s. To undo it, open that part in its own window."


def _components_under():
    """The component under each pick when faces, edges or vertices are picked: Delete is for the component then, as in
    SolidWorks (a part inside a subassembly: that part). [] when a pick lies on something else, or is a feature, plane or
    sketch of a part picked whole in the tree."""
    out = []
    for sel in Gui.Selection.getSelectionEx("", 0):
        for sub in sel.SubElementNames or [""]:
            chain = [sel.Object] + (sel.Object.getSubObjectList(sub) if sub else [])
            found = [o for o in chain if is_component(o) or inner_source(o) is not None]
            if not found or not (sub.split(".")[-1] or found[-1] is chain[-1]):
                return []
            if found[-1] not in out:
                out.append(found[-1])
    return out


def _edited_features():
    """The features under the picks when all of them lie in the part that is edited in the assembly (Edit Component),
    else []."""
    from . import asmtools, confirmdelete as cd
    editing = asmtools.editing()
    if not editing:
        return []
    out = []
    for sel in Gui.Selection.getSelectionEx("", 0):
        for sub in sel.SubElementNames or [""]:
            chain = sel.Object.getSubObjectList(sub) if sub else []
            if editing[1] not in chain:
                return []
            element = sub.split(".")[-1]
            obj = cd._maker(chain[-1], element) if element else chain[-1]
            if obj is None or cd.body_of(obj) is None or cd._helper(obj):
                return []
            if obj not in out:
                out.append(obj)
    return out


def delete_features_here(own):
    """Delete, for features of the part that is edited in the assembly."""
    from . import asmsteps, confirmdelete as cd
    doc = own[0].Document
    count = len(doc.Objects)
    cd.delete_features(own)
    Gui.ActiveDocument.Document.recompute()
    if len(doc.Objects) < count and doc is not App.ActiveDocument and not asmsteps.enabled():
        Gui.getMainWindow().statusBar().showMessage(T_UNDO_THERE % doc.Label, 8000)


def install_delete():
    """Std_Delete on components and mates asks as SolidWorks does (confirmdelete's own Delete
    handles part features and sketch entities)."""
    from . import confirmdelete as cd
    if getattr(cd, "_fw_asm_delete", False):
        return
    original = cd.handle

    def handle(*a, **k):
        try:
            edit = Gui.ActiveDocument.getInEdit() if Gui.ActiveDocument is not None else None
            edit = getattr(edit, "Object", None) if edit is not None else None
            # an active assembly is "in edit"; a part edited in context or a PM open is not ours
            if Gui.ActiveDocument is not None and (edit is None or edit.TypeId == "Assembly::AssemblyObject") \
                    and not Gui.Control.activeDialog():
                own = _edited_features()
                if own:
                    delete_features_here(own)
                    return True
                picks = assembly_picks()
                if picks:
                    confirm_delete(picks)
                    return True
                from . import asmdelete
                if asmdelete.handle():
                    return True
                under = _components_under()
                if under:
                    top = [c for c in under if is_component(c)]
                    if top:
                        confirm_delete(top)
                    for inner in under:
                        if inner not in top:
                            delete(inner)
                    return True
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: assembly Delete: %s\n" % error)
        return original(*a, **k)

    cd.handle = handle
    cd._fw_asm_delete = True


def delete(comp, ask=True):
    """Deletes the component with its mates (SolidWorks deletes a component's mates with it)."""
    inner = inner_source(comp)
    if inner is not None:
        # a part inside a subassembly: it goes from the subassembly, as SolidWorks
        top = comp.Document
        src = inner[1]
        from . import asmsteps
        with asmsteps.along(assembly_of(comp), inner[0], "Delete"):
            done = confirm_delete([src]) if ask else delete(src, ask=False)
            if done:
                _after_inner(inner[0].Document, top)
        return bool(done)
    if ask:
        return bool(confirm_delete([comp]))
    asm = assembly_of(comp)
    doc = comp.Document
    doc.openTransaction("Delete")
    try:
        _remove_component(asm, comp)
        ac.solve(asm)
    finally:
        doc.commitTransaction()
    _refresh()
    return True


def _remove_component(asm, comp):
    doc = comp.Document
    from . import asmcpattern
    asmcpattern.deleted(asm, comp)
    gone = mates_of(comp)
    ground = ac.grounded(asm).get(comp)
    for j in gone + ([ground] if ground is not None else []):
        if doc.getObject(j.Name) is not None:
            doc.removeObject(j.Name)
    from . import asmcomp
    virtual = comp.LinkedObject if asmcomp.is_virtual_sub(comp) else None
    from . import asmreorg
    asmreorg.take_away(comp)
    if virtual is not None:
        asmcomp.remove_virtual_source(virtual)      # a virtual component is kept nowhere else


class ViewMatesDialog(QtWidgets.QDialog):
    """SolidWorks' View Mates: the component's mates; double-click one to edit it."""

    def __init__(self, comp, parent=None):
        super().__init__(parent or Gui.getMainWindow())
        self.setObjectName("FW_ViewMates")
        self.setWindowTitle("View Mates: %s" % (ac.source_label(comp) if inner_source(comp) else comp.Label))
        lay = QtWidgets.QVBoxLayout(self)
        self.list = QtWidgets.QListWidget()
        self.list.setObjectName("FW_ViewMatesList")
        from . import asmpm
        self.mates = all_mates_of(comp)
        for j in self.mates:
            self.list.addItem(QtWidgets.QListWidgetItem(asmpm.sw_icon(ac.mate_type(j)), ac.mate_text(j)))
        self.list.itemDoubleClicked.connect(self._edit)
        lay.addWidget(self.list)
        close = QtWidgets.QPushButton("Close")
        close.clicked.connect(self.accept)
        lay.addWidget(close, 0, QtCore.Qt.AlignRight)
        self.resize(320, 220)

    def _edit(self, item):
        joint = self.mates[self.list.row(item)]
        if joint.Document is not App.ActiveDocument:        # a mate of the subassembly: it is changed there
            from . import asmcomp
            asmcomp._tell("View Mates", "%s belongs to the subassembly %s. Open it to change its mates."
                          % (joint.Label, joint.Document.Label))
            return
        self.accept()
        QtCore.QTimer.singleShot(0, lambda: edit_mate(joint))


REF_PROP = "FwComponentReference"
DESC_PROP = "FwComponentDescription"
REFCONFIG_PROP = "FwReferencedConfiguration"
REFDISPLAY_PROP = "FwReferencedDisplayState"


def _text_prop(comp, prop, tip):
    if not hasattr(comp, prop):
        comp.addProperty("App::PropertyString", prop, "FreeCAD", tip)
        comp.setEditorMode(prop, 2)


def component_reference(comp):
    return getattr(comp, REF_PROP, "")


def component_description(comp):
    """The component's description: its own, else the part's Description property."""
    own = getattr(comp, DESC_PROP, "")
    if own:
        return own
    doc = part_document(comp)
    try:
        from . import fileprops
        return (fileprops.value(doc, "Description") or "") if doc is not None else ""
    except Exception:
        return ""


def suppression_state(comp):
    from . import asmcomp
    if asmcomp.is_suppressed(comp):
        return "Suppressed"
    if asmcomp.is_lightweight(comp):
        return "Lightweight"
    return "Resolved"


def set_suppression_state(comp, state, scope="this"):
    """Suppressed / Resolved / Lightweight, as the Component Properties' Suppression state."""
    from . import asmcomp, configmanager
    now = suppression_state(comp)
    if scope not in ("this", None) and configmanager.table(comp.Document) is not None:
        # All / Specify configurations: the other configurations change even when this one does not
        from . import configs
        configs.suppress_component(comp, state == "Suppressed", scope)
        asmcomp.set_lightweight(comp, state == "Lightweight")
        return True
    if state == now:
        return False
    if state == "Suppressed" or now == "Suppressed":
        on = state == "Suppressed"
        if configmanager.table(comp.Document) is not None:
            from . import configs
            configs.suppress_component(comp, on, scope)
        else:
            asmcomp.suppress(comp, on)
    asmcomp.set_lightweight(comp, state == "Lightweight")
    return True


class ComponentPropertiesDialog(QtWidgets.QDialog):
    """SolidWorks' Component Properties: General properties (Component Name, Instance Id, Full
    Name, Component Reference, Component Description, Model document path), Display State specific
    properties (Hide component, Referenced display state), and Configuration specific properties
    (Referenced configuration, Suppression state, Solve as, Exclude from bill of materials,
    Envelope), with Change properties in This configuration / All configurations."""

    def __init__(self, comp, parent=None):
        super().__init__(parent or Gui.getMainWindow())
        self.comp = comp
        self.setObjectName("FW_ComponentProperties")
        self.setWindowTitle("Component Properties")
        outer = QtWidgets.QVBoxLayout(self)
        gen = QtWidgets.QGroupBox("General properties")
        form = QtWidgets.QFormLayout(gen)
        base, _, inst = comp.Label.rpartition("<")
        self.name = QtWidgets.QLineEdit(base or comp.Label)
        self.name.setObjectName("FW_ComponentName")
        form.addRow("Component Name:", self.name)
        form.addRow("Instance Id:", QtWidgets.QLabel(inst.rstrip(">") if base else "1"))
        form.addRow("Full Name:", QtWidgets.QLabel(comp.Label))
        self.reference = QtWidgets.QLineEdit(component_reference(comp))
        self.reference.setObjectName("FW_ComponentReference")
        form.addRow("Component Reference:", self.reference)
        self.description = QtWidgets.QLineEdit(component_description(comp))
        self.description.setObjectName("FW_ComponentDescription")
        form.addRow("Component Description:", self.description)
        target = _part_object(comp) if comp.TypeId == "App::Link" else comp
        path = getattr(getattr(target, "Document", None), "FileName", "") or "(not saved)"
        form.addRow("Model document path:", QtWidgets.QLabel(path))
        outer.addWidget(gen)

        disp = QtWidgets.QGroupBox("Display State specific properties")
        dl = QtWidgets.QVBoxLayout(disp)
        self.hide_box = QtWidgets.QCheckBox("Hide component")
        self.hide_box.setObjectName("FW_ComponentHide")
        # a suppressed component is out of the view because it is suppressed, not hidden: Set to
        # Resolved here brings it back shown, as SolidWorks does
        self.hide_box.setChecked(not shown(comp) and suppression_state(comp) != "Suppressed")
        dl.addWidget(self.hide_box)
        dl.addWidget(QtWidgets.QLabel("Referenced display state:"))
        self.display = QtWidgets.QListWidget()
        self.display.setObjectName("FW_ComponentDisplayStates")
        self.display.setMaximumHeight(60)
        pdoc = part_document(comp)
        from . import displaystates
        states = displaystates.names(pdoc) if pdoc is not None else []
        self.display.addItems(states or ["<Default>_Display State 1"])
        want = getattr(comp, REFDISPLAY_PROP, "") or (displaystates.active(pdoc) if pdoc is not None else None)
        hit = self.display.findItems(want or "", QtCore.Qt.MatchExactly)
        self.display.setCurrentItem(hit[0] if hit else self.display.item(0))
        dl.addWidget(self.display)
        outer.addWidget(disp)

        cfg = QtWidgets.QGroupBox("Configuration specific properties")
        cl = QtWidgets.QVBoxLayout(cfg)
        cl.addWidget(QtWidgets.QLabel("Referenced configuration:"))
        self.configs = QtWidgets.QListWidget()
        self.configs.setObjectName("FW_ComponentConfigurations")
        self.configs.setMaximumHeight(60)
        from . import fileprops
        names = fileprops.configurations(pdoc) if pdoc is not None else ["Default"]
        self.configs.addItems(names)
        from . import asmcfginst
        want = asmcfginst.configuration(comp)
        hit = self.configs.findItems(want or "", QtCore.Qt.MatchExactly)
        self.configs.setCurrentItem(hit[0] if hit else self.configs.item(0))
        cl.addWidget(self.configs)
        sbox = QtWidgets.QGroupBox("Suppression state")
        sl = QtWidgets.QHBoxLayout(sbox)
        self.states = {}
        now = suppression_state(comp)
        for name in ("Suppressed", "Resolved", "Lightweight"):
            b = QtWidgets.QRadioButton(name)
            b.setObjectName("FW_Component" + name)
            b.setChecked(name == now)
            sl.addWidget(b)
            self.states[name] = b
        cl.addWidget(sbox)
        self.rigid = self.flexible = None
        if ac.is_subassembly(comp):
            box = QtWidgets.QGroupBox("Solve as")
            row = QtWidgets.QHBoxLayout(box)
            self.rigid = QtWidgets.QRadioButton("Rigid")
            self.rigid.setObjectName("FW_ComponentRigid")
            self.flexible = QtWidgets.QRadioButton("Flexible")
            self.flexible.setObjectName("FW_ComponentFlexible")
            (self.flexible if ac.is_flexible(comp) else self.rigid).setChecked(True)
            row.addWidget(self.rigid)
            row.addWidget(self.flexible)
            cl.addWidget(box)
        from . import asminsert
        self.exclude = QtWidgets.QCheckBox("Exclude from bill of materials")
        self.exclude.setObjectName("FW_ComponentExcludeBOM")
        self.exclude.setChecked(asminsert.is_excluded(comp))
        cl.addWidget(self.exclude)
        self.envelope = QtWidgets.QCheckBox("Envelope")
        self.envelope.setObjectName("FW_ComponentEnvelope")
        self.envelope.setChecked(asminsert.is_envelope(comp))
        cl.addWidget(self.envelope)
        outer.addWidget(cfg)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Change properties in:"))
        self.this_config = QtWidgets.QRadioButton("This configuration")
        self.this_config.setObjectName("FW_ComponentThisConfig")
        self.this_config.setChecked(True)
        self.all_configs = QtWidgets.QRadioButton("All configurations")
        self.all_configs.setObjectName("FW_ComponentAllConfigs")
        self.specify = QtWidgets.QRadioButton("Specify configuration(s)")
        self.specify.setObjectName("FW_ComponentSpecifyConfigs")
        row.addWidget(self.this_config)
        row.addWidget(self.all_configs)
        row.addWidget(self.specify)
        row.addStretch(1)
        outer.addLayout(row)
        self.config_list = QtWidgets.QListWidget()
        self.config_list.setObjectName("FW_ComponentConfigList")
        self.config_list.setSelectionMode(QtWidgets.QAbstractItemView.MultiSelection)
        self.config_list.setMaximumHeight(90)
        try:
            from . import configmanager
            t = configmanager.table(comp.Document)
            names = list(t.names()) if t is not None else ["Default"]
            active = t.active() if t is not None else "Default"
        except Exception:
            names, active = ["Default"], "Default"
        for n in names:
            it = QtWidgets.QListWidgetItem(n)
            self.config_list.addItem(it)
            it.setSelected(n == active)
        # never greyed: picking a configuration in the list picks Specify configuration(s) (asmpkg356)
        from .asmpattern import _takes_over
        _takes_over(self.config_list, self.specify, True)
        outer.addWidget(self.config_list)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)

    def apply(self):
        comp = self.comp
        base, _, inst = comp.Label.rpartition("<")
        new = self.name.text().strip()
        if new and base and new != base:
            comp.Label = "%s<%s" % (new, inst)
        _text_prop(comp, REF_PROP, "Component Reference (shown in the bill of materials)")
        setattr(comp, REF_PROP, self.reference.text().strip())
        if self.description.text().strip() != component_description(comp):
            _text_prop(comp, DESC_PROP, "Component Description")
            setattr(comp, DESC_PROP, self.description.text().strip())
        pdoc = part_document(comp)
        item = self.display.currentItem()
        if item is not None and pdoc is not None:
            from . import displaystates
            if item.text() in displaystates.names(pdoc):
                _text_prop(comp, REFDISPLAY_PROP, "Referenced display state")
                setattr(comp, REFDISPLAY_PROP, item.text())
                try:
                    displaystates.activate(pdoc, item.text())
                except Exception as error:
                    App.Console.PrintLog("FreeCAD: display state: %s\n" % error)
        scope = "all" if self.all_configs.isChecked() else "this"
        if self.specify.isChecked():
            scope = [it.text() for it in self.config_list.selectedItems()] or "this"
        from . import asmconfigure
        item = self.configs.currentItem()
        if item is not None and pdoc is not None:
            from . import asmcfginst
            if item.text() != asmcfginst.configuration(comp) or scope != "this":
                _text_prop(comp, REFCONFIG_PROP, "Referenced configuration")
                setattr(comp, REFCONFIG_PROP, item.text())
                # this instance only, in the configurations Change properties in names (SolidWorks)
                asmconfigure.set_specific(comp, "config", item.text(), scope)
        state = next(n for n, b in self.states.items() if b.isChecked())
        set_suppression_state(comp, state, scope)
        if state != "Suppressed":
            comp.ViewObject.Visibility = not self.hide_box.isChecked()
        from . import asminsert
        if self.exclude.isChecked() != asminsert.is_excluded(comp) or scope != "this":
            asmconfigure.set_specific(comp, "exclude", self.exclude.isChecked(), scope)
        if self.envelope.isChecked() != asminsert.is_envelope(comp):
            asminsert.make_envelope(comp, self.envelope.isChecked())
        if self.flexible is not None and (self.flexible.isChecked() != ac.is_flexible(comp) or scope != "this"):
            asmconfigure.set_specific(comp, "flex", self.flexible.isChecked(), scope)
        _refresh()


OPEN = []       # dialogs open now (tests reach them here)


def _dialog(box, on_ok=None):
    OPEN.append(box)
    try:
        if box.exec() and on_ok is not None:
            on_ok(box)
    finally:
        OPEN.remove(box)


def view_mates(comp):
    _dialog(ViewMatesDialog(comp))


def component_properties(comp):
    _dialog(ComponentPropertiesDialog(comp), lambda box: box.apply())


# ----------------------------------------------------------------------------- mate commands
def edit_mate(joint):
    from . import asmui
    return asmui.edit_mate(joint)


def suppressed(joint):
    return bool(getattr(joint, SUPPRESS_PROP, False))


def suppress(joint, on=None):
    """Suppress / Unsuppress: the mate stays in the tree, greyed, and stops holding."""
    asm = assembly_of(joint)
    on = not suppressed(joint) if on is None else on
    doc = joint.Document
    doc.openTransaction("Suppress" if on else "Unsuppress")
    try:
        if SUPPRESS_PROP not in joint.PropertiesList:
            joint.addProperty("App::PropertyBool", SUPPRESS_PROP, "FreeCAD", "Suppressed from the mate's menu")
            joint.setPropertyStatus(SUPPRESS_PROP, "Hidden")
        setattr(joint, SUPPRESS_PROP, on)
        if on:
            joint.Suppressed = True
            ac.solve(asm)
        else:
            joint.Suppressed = False
            ac._mark(joint, ac.solve(asm))      # an unsuppressed mate that no longer solves shows its error
    finally:
        doc.commitTransaction()
    _refresh()


def flip_alignment(joint):
    asm = assembly_of(joint)
    doc = joint.Document
    doc.openTransaction("Flip Mate Alignment")
    try:
        ac.flip(asm, joint)
    finally:
        doc.commitTransaction()
    _refresh()


def delete_mate(joint):
    asm = assembly_of(joint)
    doc = joint.Document
    doc.openTransaction("Delete")
    try:
        doc.removeObject(joint.Name)
        ac.solve(asm)
    finally:
        doc.commitTransaction()
    _refresh()


# ----------------------------------------------------------------------------- the entries
def component_items(comp):
    """[(key, label, run, enabled)] in SolidWorks' order (the menu and the toolbar row)."""
    asm = assembly_of(comp)
    inner = inner_source(comp)
    fixed = inner[1] in ac.grounded(inner[0]) if inner is not None else comp in ac.grounded(asm)
    sub = ac.is_subassembly(comp)
    items = [
        ("EditPart", "Edit Subassembly" if sub else "Edit Part", lambda: edit_part(comp), True),
        ("HideComponents", "Hide Components" if shown(comp) else "Show Components", lambda: hide_show(comp), True),
        ("ChangeTransparency", "Change Transparency", lambda: change_transparency(comp), True),
        ("IsolateComponent", "Isolate", lambda: isolate(comp), True),
        ("OpenPart", "Open Subassembly" if sub else "Open Part", lambda: open_part(comp), part_document(comp) is not None),
        ("FixFloat", "Float" if fixed else "Fix", lambda: fix_float(comp), True),
        ("ViewMates", "View Mates", lambda: view_mates(comp), bool(mates_of(comp))),
        ("ComponentProperties", "Component Properties...", lambda: component_properties(comp), True),
    ] + _subassembly_items(comp) + _speedpak_items(comp) + _toolbox_items(comp) + _envelope_items(comp)
    # no greyed entries: Open Part on a virtual part (it has no file) and View Mates on a
    # component without mates are left out, as the entries SolidWorks lists only when they apply
    return [i for i in items if i[3] or i[0] not in ("OpenPart", "ViewMates")]


def _subassembly_items(comp):
    """A subassembly: Make Subassembly Flexible / Make Subassembly Rigid (SolidWorks' context toolbar)."""
    if not ac.is_subassembly(comp):
        return []
    asm = assembly_of(comp)
    flex = ac.is_flexible(comp)
    label = "Make Subassembly Rigid" if flex else "Make Subassembly Flexible"
    from . import asmmenubar
    return [("FlexibleRigid", label, lambda: _in_transaction(comp.Document, label,
                                                             lambda: ac.set_flexible(asm, comp, not flex)), True),
            ("DissolveSubassembly", "Dissolve Subassembly",
             lambda: _in_transaction(comp.Document, "Dissolve Subassembly", lambda: asmmenubar.dissolve(asm, comp)), True)]


# ----------------------------------------------------------------------------- SolidWorks' A1 / A2 menus
def _picked_or(comp):
    """The components picked with comp, in the order they were picked (comp first when it is not among them). A pick that
    goes through comp is comp, not the subassembly round it: Suppress on a part inside a subassembly took the whole
    subassembly along."""
    out = []
    try:
        # full paths: a component picked in the graphics area or the tree is selected as
        # "Assembly" + "Component.Face3", whose top object is the assembly, not the component
        for sel in Gui.Selection.getSelectionEx("", 0):
            root = sel.Object
            for sub in (list(sel.SubElementNames) or [""]):
                found = root if is_component(root) else None
                if found is None and sub:
                    try:
                        chain = root.getSubObjectList(sub)
                    except Exception:
                        chain = []
                    found = comp if comp in chain else next((o for o in chain[1:] if is_component(o)), None)
                if found is not None and found not in out:
                    out.append(found)
    except Exception as _fw_err:
        _fw_log("asmmenu.py:797", _fw_err)
    return out if comp in out else [comp] + out


def sw_component_rows(comp):
    """SolidWorks' component context toolbar (screen read 2, A1/A2): row 1 (10) and row 2 (3), as
    [(key, label, run, enabled)]."""
    from . import asmcomp
    asm = assembly_of(comp)
    sub = ac.is_subassembly(comp)
    word = "Subassembly" if sub else "Part"
    sup = asmcomp.is_suppressed(comp)
    row1 = [("OpenPart", "Open %s" % word, lambda: open_part(comp), part_document(comp) is not None),
            ("OpenPartInPosition", "Open %s in Position" % word, lambda: asmcomp.open_part_in_position(comp),
             part_document(comp) is not None),
            ("OpenDrawing", "Open Drawing", lambda: asmcomp.open_drawing(comp), True),
            ("EditPart", "Edit %s" % word, lambda: edit_part(comp), not sup),
            ("HideComponents", "Hide Components" if shown(comp) else "Show Components", lambda: hide_show(comp), not sup),
            ("ChangeTransparency", "Change Transparency", lambda: change_transparency(comp), not sup),
            ("SuppressComponent", "Set to Resolved" if sup else "Suppress",
             lambda: _in_transaction(comp.Document, "Suppress", lambda: _suppress_picked(comp, not sup)), True),
            ("MateComponent", "Mate", lambda: _run(comp, "SWStyle_Mate"), not sup),
            ("ViewMates", "View Mates", lambda: view_mates(comp), bool(all_mates_of(comp))),
            ("ComponentProperties", "Component Properties...", lambda: component_properties(comp), True)]
    row2 = [("ZoomSelection", "Zoom to Selection", lambda: _zoom_to(comp), not sup),
            ("ComponentPreview", "Component Preview Window", lambda: _run(comp, "SWStyle_ComponentPreview"), not sup),
            ("Appearances", "Appearances", lambda: _appearance(comp), not sup)]
    if sub:     # SolidWorks 2024 live read (11-19): the flexible / rigid switch ends row 2 of a subassembly (pkg211)
        row2 += [i for i in _subassembly_items(comp) if i[0] == "FlexibleRigid"]
    return row1, row2


def _appearance(comp):
    """The component row's Appearances: SolidWorks' drop-down (Part / Component levels)."""
    from . import asmappearance
    asm = ac.assembly_of(comp.Document)
    return asmappearance.edit_appearance(asm, comp) if asm is not None else None


def _suppress_picked(comp, on):
    """Suppress / Set to Resolved on the right-clicked component and the others picked with it
    (SolidWorks applies it to the whole selection), with one solve at the end."""
    from . import asmcomp
    comps = [c for c in _picked_or(comp) if asmcomp.is_suppressed(c) != on]
    if comp not in comps and asmcomp.is_suppressed(comp) != on:
        comps.insert(0, comp)
    from . import configmanager
    if configmanager.table(comp.Document) is not None:
        for c in comps:
            _suppress(c, on)
        return
    for c in comps:
        asmcomp.suppress(c, on, solve=False)
    if not on and comps:
        ac.solve(assembly_of(comp))


def _suppress(comp, on):
    """Suppress / Set to Resolved: in the active configuration when the assembly has a
    configuration table (SolidWorks suppresses in This Configuration)."""
    from . import asmcomp, configmanager
    if configmanager.table(comp.Document) is not None:
        from . import configs
        return configs.suppress_component(comp, on, "this")
    return asmcomp.suppress(comp, on)


def add_configuration(comp, name=None):
    """Add Configuration... on a component: a new configuration of the component's part."""
    from . import configs
    if name is None:
        name, ok = QtWidgets.QInputDialog.getText(Gui.getMainWindow(), "Add Configuration",
                                                  "Configuration name for %s:" % ac.part_name(comp))
        if not ok:
            return None
    return configs.add_configuration_to_part(comp, name)


def _folder(comps):
    from . import asmfolder
    return asmfolder.add_components_to_new_folder(comps)


def _new_folder(asm):
    from . import asmfolder
    return asmfolder.create_new_folder(asm)


def _zoom_to(comp):
    _select(comp)
    try:
        Gui.SendMsgToActiveView("ViewSelection")
    except Exception:
        Gui.runCommand("Std_ViewBoxZoom", 0)


def _add_to_library(comp):
    from . import designlib
    return designlib.add_panel([comp])


TRIAD = {}


def move_with_triad(comp):
    """SolidWorks' Move with Triad: arrows move the component along X/Y/Z, rings turn it about
    them (FreeCAD's transform dragger on the component). On leaving it the mates solve again;
    a move the mates do not allow goes back, as SolidWorks springs it back."""
    asm = assembly_of(comp)
    gdoc = Gui.getDocument(comp.Document.Name)
    if asm is None or gdoc is None:
        return False
    if gdoc.getInEdit() is not None:
        gdoc.resetEdit()
    Gui.Selection.clearSelection()
    Gui.Selection.addSelection(comp.Document.Name, asm.Name, comp.Name + ".")
    comp.Document.openTransaction("Move with Triad")
    try:
        TRIAD.update(comp=comp, asm=asm, start=App.Placement(comp.Placement))
        try:
            gdoc.setEdit(asm, 1, comp.Name + ".")      # 1: Transform (arrows and rings)
        except Exception:
            gdoc.setEdit(comp, 1)
    except BaseException:
        try:
            comp.Document.abortTransaction()
        except Exception:
            pass
        raise
    TRIAD["vp"] = gdoc.getInEdit()
    _triad_menu_on(gdoc)
    _triad_sw_look(gdoc)
    timer = QtCore.QTimer()
    timer.setInterval(200)
    timer.timeout.connect(lambda: _triad_tick(gdoc, timer))
    TRIAD["timer"] = timer
    timer.start()
    return True


def _triad_tick(gdoc, timer):
    try:
        cur = gdoc.getInEdit()
        TRIAD["comp"].Name
    except Exception:
        # the document closed while the triad was up: nothing to solve or commit
        timer.stop()
        flt = TRIAD.get("filter")
        if flt is not None:
            try:
                flt[0].removeEventFilter(flt[1])
            except Exception as _fw_err:
                _fw_log("asmmenu.py:939", _fw_err)
        TRIAD.clear()
        return
    if cur is not None and cur is TRIAD.get("vp"):
        return
    timer.stop()
    end_triad()


TRIAD_BOXES = ("Show Translate XYZ Box", "Show Translate Delta XYZ Box", "Show Rotate Delta XYZ Box")


def triad_apply(comp, which, x, y, z):
    """The triad's value boxes: Translate XYZ puts the component's origin at (x, y, z);
    Translate Delta moves it by them; Rotate Delta turns it by x, y, z degrees about X, Y, Z
    through its origin."""
    pl = App.Placement(comp.Placement)
    if which == TRIAD_BOXES[0]:
        pl.Base = App.Vector(x, y, z)
    elif which == TRIAD_BOXES[1]:
        pl.Base = pl.Base + App.Vector(x, y, z)
    else:
        rot = App.Rotation(App.Vector(0, 0, 1), z).multiply(App.Rotation(App.Vector(0, 1, 0), y)).multiply(
            App.Rotation(App.Vector(1, 0, 0), x))
        pl.Rotation = rot.multiply(pl.Rotation)
    comp.Placement = pl
    return pl


class _TriadBox(QtWidgets.QFrame):
    def __init__(self, comp, which, pos):
        super().__init__(Gui.getMainWindow(), QtCore.Qt.Tool | QtCore.Qt.FramelessWindowHint)
        self.setObjectName("FW_TriadBox")
        self.setFrameShape(QtWidgets.QFrame.Box)
        self.comp, self.which = comp, which
        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        start = comp.Placement.Base if which == TRIAD_BOXES[0] else App.Vector()
        self.fields = []
        for axis, v in zip("XYZ", (start.x, start.y, start.z)):
            f = QtWidgets.QDoubleSpinBox()
            f.setObjectName("FW_TriadBox" + axis)
            f.setRange(-1e6, 1e6)
            f.setDecimals(2)
            f.setSuffix("deg" if which == TRIAD_BOXES[2] else "mm")
            f.setValue(v)
            f.setToolTip(axis)
            lay.addWidget(f)
            self.fields.append(f)
        ok = QtWidgets.QPushButton("Apply")
        ok.setObjectName("FW_TriadBoxApply")
        ok.clicked.connect(self.apply)
        lay.addWidget(ok)
        self.move(pos)

    def apply(self):
        triad_apply(self.comp, self.which, *[f.value() for f in self.fields])
        self.comp.Document.recompute()
        self.close()


def triad_box(which, pos=None):
    comp = TRIAD.get("comp")
    if comp is None:
        return None
    pos = pos or QtGui.QCursor.pos()
    box = _TriadBox(comp, which, pos)
    TRIAD["box"] = box
    box.show()
    return box


class _TriadMenuFilter(QtCore.QObject):
    def eventFilter(self, obj, event):
        if isinstance(event, QtCore.QEvent) and TRIAD.get("comp") is not None and event.type() in (
                QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseButtonRelease):
            _triad_click_ends(event)
            return False
        if isinstance(event, QtCore.QEvent) and event.type() == QtCore.QEvent.ContextMenu and TRIAD.get("comp") is not None:
            menu = QtWidgets.QMenu(Gui.getMainWindow())
            menu.setObjectName("FW_TriadMenu")
            for name in TRIAD_BOXES:
                a = menu.addAction(name)
                a.triggered.connect(lambda _=False, n=name, p=event.globalPos(): triad_box(n, p))
            TRIAD["menu"] = menu
            menu.popup(event.globalPos())
            return True
        return False


def _triad_menu_on(gdoc):
    try:
        view = gdoc.ActiveView.graphicsView()
        target = view.viewport() if hasattr(view, "viewport") else view
    except Exception:
        return
    f = _TriadMenuFilter(target)
    target.installEventFilter(f)
    TRIAD["filter"] = (target, f)


def _triad_dragger(gdoc):
    try:
        from pivy import coin
        sa = coin.SoSearchAction()
        sa.setType(coin.SoType.fromName("SoTransformDragger"))
        sa.setInterest(coin.SoSearchAction.FIRST)
        sa.setSearchingAll(True)
        sa.apply(gdoc.ActiveView.getSceneGraph())
        path = sa.getPath()
        return path.getTail() if path is not None else None
    except Exception as _fw_err:
        _fw_log("asmmenu.py:triad dragger", _fw_err)
        return None


def _triad_sw_look(gdoc):
    """SolidWorks' Move with Triad shows the triad alone: no PropertyManager (the FeatureManager
    tree stays up) and no U/V/W labels on the arrows (red X, green Y, blue Z only)."""
    drag = _triad_dragger(gdoc)
    TRIAD["dragger"] = drag         # read by checks only, never while it drags
    if drag is not None:
        for name in ("xAxisLabel", "yAxisLabel", "zAxisLabel"):
            try:
                drag.getField(name).setValue(" ")       # an empty label crashes the dragger
            except Exception as _fw_err:
                _fw_log("asmmenu.py:triad label", _fw_err)

    def tree():
        if TRIAD.get("comp") is None:
            return
        try:
            from . import shell
            sh = shell.shell()
            if sh is not None and sh.left_pane is not None:
                sh.left_pane.select_name("Model")
        except Exception as _fw_err:
            _fw_log("asmmenu.py:triad tree", _fw_err)
    for ms in (100, 400, 900):      # after the pane's own switch to the Transform page
        QtCore.QTimer.singleShot(ms, tree)


def _triad_click_ends(event):
    """A click in empty space (a click, not a drag, on no component) ends Move with Triad, as SolidWorks.
    (The dragger is not asked whether it was hit: reading it from Python while it drags crashes.)"""
    t = event.type()
    if t == QtCore.QEvent.MouseButtonPress and event.button() == QtCore.Qt.LeftButton:
        TRIAD["press"] = event.pos()
        return
    if t == QtCore.QEvent.MouseButtonRelease and event.button() == QtCore.Qt.LeftButton:
        start = TRIAD.pop("press", None)
        if start is None or (event.pos() - start).manhattanLength() > 3:
            return                          # a drag (the triad's arrows and rings, or the view)
        try:
            pre = Gui.Selection.getPreselection()
            if pre is not None and getattr(pre, "ObjectName", ""):
                return
        except Exception as _fw_err:
            _fw_log("asmmenu.py:triad presel", _fw_err)
        comp = TRIAD.get("comp")
        if comp is None:
            return
        if _near_triad(comp, event):
            return                          # a click on (or just off) the triad's arrows and rings
        gdoc = Gui.getDocument(comp.Document.Name)
        QtCore.QTimer.singleShot(0, lambda: gdoc.resetEdit() if gdoc is not None and gdoc.getInEdit() is not None else None)


TRIAD_NEAR_PX = 90


def _near_triad(comp, event):
    """True for a click within TRIAD_NEAR_PX of the triad's centre on screen (the component's
    origin, where FreeCAD puts the dragger): a missed arrow does not end Move with Triad."""
    try:
        gdoc = Gui.getDocument(comp.Document.Name)
        view = gdoc.ActiveView
        widget = view.graphicsView()
        widget = widget.viewport() if hasattr(widget, "viewport") else widget
        asm = TRIAD.get("asm")
        base = comp.Placement.Base
        if asm is not None and hasattr(asm, "getGlobalPlacement"):
            base = asm.getGlobalPlacement().multVec(base)
        sx, sy = viewpixel.on_screen(view, base)
        ratio = widget.devicePixelRatioF()
        px, py = event.pos().x() * ratio, (widget.height() - event.pos().y()) * ratio
        return ((px - sx) ** 2 + (py - sy) ** 2) ** 0.5 <= TRIAD_NEAR_PX * ratio
    except Exception as _fw_err:
        _fw_log("asmmenu.py:triad near", _fw_err)
        return False


def end_triad():
    comp, asm = TRIAD.get("comp"), TRIAD.get("asm")
    flt = TRIAD.get("filter")
    if flt is not None:
        try:
            flt[0].removeEventFilter(flt[1])
        except Exception as _fw_err:
            _fw_log("asmmenu.py:1043", _fw_err)
    TRIAD.clear()
    if comp is None:
        return False
    ok = ac.solve(asm)
    doc = comp.Document
    doc.commitTransaction()
    doc.recompute()
    try:                    # back in the assembly, as SolidWorks
        from . import asmui
        gdoc = Gui.getDocument(doc.Name)
        if gdoc is not None and gdoc.getInEdit() is None:
            asmui.activate(asm)
    except Exception as _fw_err:
        _fw_log("asmmenu.py:1057", _fw_err)
    return ok


def sw_component_items(comp, long_form=False):
    """The "Component (name)" section of SolidWorks' A1 / A2 menus: [(key, label, run, enabled,
    short)], short False for the long-form-only entries (Add to Library, Set to Lightweight,
    Add/Edit Mates, Reload, Replace Components, Add Configuration...)."""
    from . import asmcomp, asminsert
    asm = assembly_of(comp)
    doc = comp.Document
    inner = inner_source(comp)
    fixed = inner[1] in ac.grounded(inner[0]) if inner is not None else comp in ac.grounded(asm)
    temp = asmcomp.is_temporary(comp)
    light = asmcomp.is_lightweight(comp)
    picked = _picked_or(comp)
    can_virtual = comp.TypeId == "App::Link" and not asminsert.is_virtual(comp) and part_document(comp) is not None
    out = [
        ("MakeVirtual", "Make Virtual", lambda: _in_transaction(doc, "Make Virtual", lambda: asminsert.make_virtual(asm, comp)),
         can_virtual, True),
        ("IsolateComponent", "Isolate", lambda: isolate(comp), True, True),
        ("ConfigureComponent", "Configure Component", lambda: _configure(comp), True, True),
        ("AddToLibrary", "Add to Library", lambda: _add_to_library(comp), True, False),
        ("ComponentDisplay", "Component Display", [(n, n, (lambda n=n: asmcomp.component_display(comp, n)),
                                                    asmcomp.display_of(comp) == n) for n, _m in asmcomp.DISPLAYS], True, True),
        ("Lightweight", "Set to Resolved" if light else "Set to Lightweight",
         lambda: asmcomp.set_lightweight(comp, not light), True, False),
        ("FixFloat", "Float" if fixed else "Fix", lambda: fix_float(comp), True, True),
        ("MoveWithTriad", "Move with Triad", lambda: move_with_triad(comp), True, True),   # a fixed part springs back (its Fix holds it)
        ("AddEditMates", "Add/Edit Mates", lambda: _run(comp, "SWStyle_Mate"), True, False),
        ("TemporaryFix", "Release Temporary Fix/Group" if temp else "Temporary Fix/Group",
         lambda: _in_transaction(doc, "Temporary Fix/Group",
                                 (lambda: asmcomp.release_temporary(asm)) if temp else (lambda: asmcomp.temporary_fix(asm, picked))),
         True, True),
        ("FormNewSubassembly", "Form New Subassembly", lambda: form_new_subassembly(comp, asm, picked), True, True),
        ("Reload", "Reload", lambda: asmcomp.reload(comp), part_document(comp) is not None, False),
        ("ReplaceComponents", "Replace Components", lambda: asmcomp.replace_dialog(comp), True, False),
        ("SavePartExternal", "Save Part (in External File)", lambda: _save_external(picked),
         asminsert.is_virtual(comp) and comp.TypeId == "App::Link" and comp in ac.components(asm), True),
        ("SaveAssemblyExternal", "Save Assembly (in External File)",
         lambda: _in_transaction(doc, "Save Assembly (in External File)", lambda: asmcomp.save_sub_external(asm, comp)),
         asmcomp.is_virtual_sub(comp), True),
        ("MakeIndependent", "Make Independent",       # asmpkg378: SolidWorks asks first (SW read 1127b)
         (lambda: confirm_new_name(lambda: _in_transaction(doc, "Make Independent", lambda: asmcomp.make_nested_independent(comp))))
         if inner is not None
         else (lambda: confirm_new_name(lambda: _in_transaction(doc, "Make Independent", lambda: asmcomp.make_independent(asm, comp)))),
         inner is not None or len(asmcomp.instances(asm, comp)) > 1, True),     # inner: the subassembly too (asmpkg357)
        ("CopyWithMates", "Copy with Mates", lambda: _run(comp, "SWStyle_CopyWithMates"), True, True),
        # SolidWorks lists it in the short menu of a part that has in-context references
        ("ExternalRefs", "External References...", lambda: _external_refs(comp), _has_refs(comp), True),
        ("AddConfiguration", "Add Configuration...", lambda: add_configuration(comp),
         part_document(comp) is not None, False),
        ("DeleteComponent", "Delete", lambda: delete(comp), True, True),
        ("AddToNewFolder", "Add to New Folder", lambda: _folder(picked), True, True),
        ("CreateNewFolder", "Create New Folder", lambda: _new_folder(asm), True, True),
    ] + [(k, l, r, e, True) for k, l, r, e in _subassembly_items(comp)]
    out = _in_context_items(comp) + out
    # entries SolidWorks lists only when they apply (not greyed): Save Part on a virtual
    # component, External References... on a part that has some
    out = [i for i in out if not (i[0] in ("SavePartExternal", "SaveAssemblyExternal", "ExternalRefs", "MakeVirtual",
                                           "Reload", "MakeIndependent", "AddConfiguration", "FormNewSubassembly")
                                  and not i[3])]
    return out if long_form else [i for i in out if i[4]]


def _picked_inner():
    """The parts inside subassemblies that are picked (the deepest component on each picked path)."""
    out = []
    for sel in Gui.Selection.getSelectionEx("", 0):
        for sub in sel.SubElementNames or ():
            try:
                chain = sel.Object.getSubObjectList(sub)
            except Exception:
                continue
            found = [o for o in chain[1:] if inner_source(o) is not None]
            if found and found[-1] not in out:
                out.append(found[-1])
    return out


ORIGIN_CHOICES = (
    ("parent", "Reuse the parent assembly origin", "The origin of the subassembly is the same as the origin of the parent assembly."),
    ("first", "Use the origin of the first selected component",
     "The origin of the subassembly is the same as the origin of the first selected component: %s"),
    ("manual", "Manually select the subassembly origin", "Choose a point or vertex in the model to use as the origin for the subassembly."))
_PARAM = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Assembly"


def _dont_ask(key):
    try:
        return App.ParamGet(_PARAM).GetString(key, "")
    except Exception:
        return ""


def _remember(key, value):
    try:
        App.ParamGet(_PARAM).SetString(key, value)
    except Exception as _fw_err:
        _fw_log("asmmenu.py:remember", _fw_err)


def ask_origin(first_label, done):
    """SolidWorks' Form New Subassembly question (SW read 1127b): "Specify the origin for the subassembly:"
    with its three choices, Don't show again and Cancel. done(choice) runs on a choice ("parent", "first",
    "manual"); Cancel runs nothing. With Don't show again the choice is kept and the question not asked."""
    kept = _dont_ask("FormSubassemblyOrigin")
    if kept in [c[0] for c in ORIGIN_CHOICES] or not App.GuiUp:
        return done(kept or "parent")
    dlg = QtWidgets.QDialog(Gui.getMainWindow())
    dlg.setObjectName("FW_SubassemblyOriginDialog")
    dlg.setWindowTitle("FreeCAD")
    dlg.setAttribute(QtCore.Qt.WA_DeleteOnClose)
    dlg.setMinimumWidth(540)
    lay = QtWidgets.QVBoxLayout(dlg)
    head = QtWidgets.QLabel("Specify the origin for the subassembly:")
    f = head.font(); f.setPointSizeF(f.pointSizeF() * 1.3); head.setFont(f)
    lay.addWidget(head)
    dont = QtWidgets.QCheckBox("Don't show again")
    dont.setObjectName("FW_SubassemblyOriginDontShow")
    for key, text, tip in ORIGIN_CHOICES:
        b = QtWidgets.QCommandLinkButton(text, tip % first_label if "%s" in tip else tip)
        b.setObjectName("FW_SubassemblyOrigin_" + key)

        def go(*_a, key=key):
            if dont.isChecked():
                _remember("FormSubassemblyOrigin", key)
            dlg.accept()
            from . import safe_later as _sl
            _sl.later(0, lambda: done(key), dlg, "objectName")
        b.clicked.connect(go)
        lay.addWidget(b)
    row = QtWidgets.QHBoxLayout()
    row.addWidget(dont)
    row.addStretch(1)
    cancel = QtWidgets.QPushButton("Cancel")
    cancel.setObjectName("FW_SubassemblyOriginCancel")
    cancel.clicked.connect(dlg.reject)
    row.addWidget(cancel)
    lay.addLayout(row)
    dlg.open()
    return dlg


def confirm_new_name(done):
    """SolidWorks' Make Independent question (SW read 1127b): "Save components with new name?" /
    "Do you want to save and replace the selected components with a new component name?", Don't show
    again, OK / Cancel. done() runs on OK."""
    if _dont_ask("MakeIndependentAsk") == "no" or not App.GuiUp:
        return done()
    box = QtWidgets.QMessageBox(QtWidgets.QMessageBox.Warning, "FreeCAD", "Save components with new name?",
                                QtWidgets.QMessageBox.Ok | QtWidgets.QMessageBox.Cancel, Gui.getMainWindow())
    box.setObjectName("FW_MakeIndependentConfirm")
    box.setInformativeText("Do you want to save and replace the selected components with a new component name?")
    dont = QtWidgets.QCheckBox("Don't show again")
    dont.setObjectName("FW_MakeIndependentDontShow")
    box.setCheckBox(dont)
    box.setAttribute(QtCore.Qt.WA_DeleteOnClose)

    def finished(result):
        if box.clickedButton() is box.button(QtWidgets.QMessageBox.Ok):
            if dont.isChecked():
                _remember("MakeIndependentAsk", "no")
            from . import safe_later as _sl
            _sl.later(0, done, Gui.getMainWindow(), "objectName")
    box.finished.connect(finished)
    box.open()
    return box


class _OriginPick(object):
    """Manually select the subassembly origin: the next point or vertex picked is the origin."""

    def __init__(self, frame, done):
        self.frame, self.done = frame, done
        Gui.Selection.clearSelection()
        Gui.Selection.addObserver(self, 0)
        Gui.getMainWindow().statusBar().showMessage("Choose a point or vertex in the model to use as the origin for the subassembly.")
        global ORIGIN_PICK
        ORIGIN_PICK = self

    def addSelection(self, doc, obj, sub, pnt):
        from . import safe_later as _sl
        _sl.later(0, self._take, Gui.getMainWindow(), "objectName")

    def removeSelection(self, *a):
        pass

    def clearSelection(self, *a):
        pass

    def _take(self):
        point = None
        for sel in Gui.Selection.getSelectionEx("", 0):
            for so in sel.SubObjects:
                if getattr(so, "ShapeType", "") == "Vertex":
                    point = App.Vector(so.Point)
        if point is None:
            return
        self.stop()
        local = self.frame.inverse().multVec(point)
        Gui.Selection.clearSelection()
        self.done(App.Placement(local, App.Rotation()))

    def stop(self):
        global ORIGIN_PICK
        try:
            Gui.Selection.removeObserver(self)
        except Exception:
            pass
        if ORIGIN_PICK is self:
            ORIGIN_PICK = None
        Gui.getMainWindow().statusBar().clearMessage()


ORIGIN_PICK = None


def _frame_of(asm, holder=None):
    """The assembly's frame in the model (a subassembly: through its component in the top assembly)."""
    try:
        pl = asm.getGlobalPlacement() if holder is None else holder.getGlobalPlacement().multiply(asm.Placement)
        return App.Placement(pl)
    except Exception:
        return App.Placement(asm.Placement)


def form_new_subassembly(comp, asm, picked):
    """Form New Subassembly. On a part inside a subassembly (picked from the top assembly), as SolidWorks the new
    subassembly is made at that part's level: inside the subassembly, from its own components (rcmenus Q69).
    asmpkg378 (SW read 1127b): it first asks where the subassembly's origin goes."""
    from . import asmcomp
    inner = inner_source(comp)
    if inner is None:
        comps = [c for c in picked if c is not None] or [comp]
        frame = _frame_of(asm)

        def make(origin):
            return _in_transaction(comp.Document, "Form New Subassembly",
                                   lambda: asmcomp.form_new_subassembly(asm, picked, origin=origin))
    else:
        sub_asm, src = inner
        comps = []
        for p in _picked_inner() + list(picked):        # in the order they were picked, as at the top level
            other = inner_source(p)
            if other is not None and other[0] is sub_asm and other[1] not in comps:
                comps.append(other[1])
        if src not in comps:
            comps.insert(0, src)
        holder = next((o for o in comp.InList if ac.is_subassembly(o)), None)
        frame = _frame_of(sub_asm, holder)

        def make(origin):
            from . import asmsteps
            sub_doc = src.Document
            with asmsteps.along(asm, sub_asm, "Form New Subassembly"):
                sub_doc.openTransaction("Form New Subassembly")
                try:
                    made = asmcomp.form_new_subassembly(sub_asm, comps, origin=origin)
                    # the top assembly's copies follow inside the same step: rebuilt after it, their changes made a
                    # "Delete" step of their own (SolidWorks: one Undo step)
                    _after_inner(sub_doc, comp.Document)
                finally:
                    sub_doc.commitTransaction()
            _refresh()
            return made

    def chosen(key):
        if key == "first":
            return make(App.Placement(comps[0].Placement))
        if key == "manual":
            return _OriginPick(frame, make)
        return make(None)
    return ask_origin(comps[0].Label, chosen)


def _has_refs(comp):
    try:
        from . import asmextref
        body = asmextref._body_of(comp)
        return body is not None and bool(asmextref.binders(body.Document))
    except Exception as _fw_err:
        _fw_log("asmmenu.py:1132", _fw_err)
        return False


def _external_refs(comp):
    from . import asmextref
    return asmextref.list_external_references(comp)


def picked_face_of(comp):
    """The flat face of comp picked in the graphics area, else None."""
    asm = assembly_of(comp)
    for sel in Gui.Selection.getSelectionEx("", 0):
        for sub in sel.SubElementNames or []:
            ref = ac.reference(asm, sel.Object, sub) if sub else None
            if ref and ref[0] is comp and ref[1].split(".")[-1].startswith("Face"):
                return ref[1]
    return None


def _in_context_items(comp):
    """While a part is edited in context: Sketch on a face of another component makes the sketch
    through an external reference (SolidWorks' in-context sketch)."""
    from . import asmtools
    ed = asmtools.editing()
    if not ed or ed[1] is comp:
        return []
    face = picked_face_of(comp)
    if face is None:
        return []

    def run():
        from . import asmextref
        doc = ed[1].getLinkedObject(True).Document
        doc.openTransaction("Sketch")
        try:
            _b, sk = asmextref.sketch_on_reference(ed[0], ed[1], comp, face)
        finally:
            doc.commitTransaction()
        if sk is not None:      # edited in place, through the component in the assembly
            body = ed[1].getLinkedObject(True)
            try:
                Gui.getDocument(ed[0].Document.Name).setEdit(ed[0], 0, "%s.%s.%s." % (ed[1].Name, body.Name, sk.Name))
            except Exception as error:
                App.Console.PrintLog("FreeCAD: in-context sketch edit: %s\n" % error)
                from . import fwtell
                fwtell.tell("The sketch was made, but it could not be opened for editing in the assembly.", error)
        return sk
    return [("InContextSketch", "Sketch", run, True, True)]


def _save_external(comps):
    from . import asmsavepart
    return asmsavepart.open_dialog(comps)


def _toolbox_items(comp):
    """A Toolbox component: Edit Toolbox Definition (its Configure Component PM, size and length)."""
    from . import toolbox
    if not toolbox.is_fastener(comp):
        return []
    asm = assembly_of(comp)
    out = [("EditToolbox", "Edit Toolbox Definition", lambda: toolbox.open_fastener(asm, [comp]), True)]
    if getattr(comp, "FwFastenerGroup", ""):      # put in by Smart Fasteners
        out.insert(0, ("EditSmartFastener", "Edit Smart Fastener", lambda: toolbox.edit_smart_fasteners(asm, [comp]), True))
    return out


def _envelope_items(comp):
    """An envelope: Select Using Envelope..., Show/Hide Using Envelope..."""
    from . import asmenvelope
    return asmenvelope.menu_items(comp)


def _speedpak_items(comp):
    """Add SpeedPak / Remove SpeedPak (in the menu only)."""
    from . import asmspeedpak as sp
    doc = comp.Document
    if sp.is_speedpak(getattr(comp, "LinkedObject", None)):
        return [("SpeedPak", "Remove SpeedPak", lambda: _in_transaction(doc, "Remove SpeedPak", lambda: sp.remove(comp)), True)]
    return [("SpeedPak", "Add SpeedPak", lambda: sp.open_panel(comp), sp.can_add(comp))]     # its PM, as SolidWorks


def _in_transaction(doc, name, run):
    doc.openTransaction(name)
    try:
        run()
    finally:
        doc.commitTransaction()
    _refresh()


def _configure(obj):
    from . import asmconfigure
    return asmconfigure.configure_component(obj) if not is_mate(obj) else asmconfigure.configure_mate(obj)


def mate_items(joint):
    items = [("EditMate", "Edit Feature", lambda: edit_mate(joint), True),
             ("SuppressMate", "Unsuppress" if suppressed(joint) else "Suppress", lambda: suppress(joint), True),
             ("ConfigureFeature", "Configure Feature", lambda: _configure(joint), True)]
    from . import asmconfigure
    if asmconfigure.has_value(joint):
        items.append(("ConfigureDimension", "Configure Dimension", lambda: _configure(joint), True))
        from . import asmlink
        items.append(("LinkValues", "Link Values", lambda: asmlink.link_dialog(picked_mates(joint)), True))
        if asmlink.tag(joint):
            items.append(("UnlinkValue", "Unlink Value", lambda: asmlink.unlink_command(picked_mates(joint)), True))
    if ac.mate_type(joint) not in ac.MECHANICAL + ac.LIMITS + ("Symmetric", "Width"):
        items.append(("FlipMate", "Flip Mate Alignment", lambda: flip_alignment(joint), not suppressed(joint)))
    from . import asmreplace
    if asmreplace.can_replace(joint):
        items.append(("ReplaceMate", "Replace Mate Entities", lambda: asmreplace.replace_entities(joint), True))
    from . import asmautorepair as ar
    if ar.missing_refs(joint):
        items.append(("AutoRepair", "Auto Repair", lambda: ar.auto_repair(assembly_of(joint), picked_mates(joint)), True))
    items.append(("AddToNewFolder", "Add to New Folder", lambda: add_to_new_folder(joint), True))
    return items


def picked_mates(joint):
    """The mates picked in the tree with joint (the one right-clicked) first."""
    out = [joint]
    try:
        for sel in Gui.Selection.getSelection():
            if sel is not joint and is_mate(sel):
                out.append(sel)
    except Exception as _fw_err:
        _fw_log("asmmenu.py:1242", _fw_err)
    return out


def add_to_new_folder(joint):
    from . import asmfolder
    return asmfolder.add_to_new_folder(picked_mates(joint))


def folder_items(folder):
    """A folder's menu. SolidWorks acts on everything in it: a components folder hides, shows,
    suppresses or resolves its components; a mates folder suppresses or unsuppresses its mates."""
    from . import asmfolder
    own = []
    if asmfolder.is_component_folder(folder):
        comps = list(asmfolder.component_members(folder))
        shown = any(_visible(c) for c in comps)
        off = comps and all(suppression_state(c) == "Suppressed" for c in comps)
        own = [("HideComponents", "Hide Components", lambda: folder_visibility(folder, False), bool(comps) and shown),
               ("ShowComponents", "Show Components", lambda: folder_visibility(folder, True), bool(comps) and not shown),
               ("SuppressFolder", "Set to Resolved" if off else "Suppress",
                lambda: folder_suppression(folder, not off), bool(comps))]
    elif asmfolder.is_folder(folder):
        mates = list(asmfolder.members(folder))
        off = mates and all(suppressed(j) for j in mates)
        own = [("SuppressFolder", "Unsuppress" if off else "Suppress",
                lambda: folder_suppression(folder, not off), bool(mates))]
    return own + [("DissolveFolder", "Dissolve Folder", lambda: asmfolder.remove_folder(folder), True),
                  ("DeleteFolder", "Delete...", lambda: asmfolder.remove_folder(folder, "Delete"), True)]


def _visible(comp):
    try:
        return bool(comp.ViewObject.Visibility)
    except Exception:
        return False


def folder_visibility(folder, on):
    """Hide Components / Show Components on a components folder: every component in it."""
    from . import asmfolder

    def go():
        for c in asmfolder.component_members(folder):
            try:
                if suppression_state(c) != "Suppressed":
                    c.ViewObject.Visibility = on
            except Exception as error:
                App.Console.PrintLog("FreeCAD: folder visibility: %s\n" % error)
    one_step(folder.Document, on, go)
    _refresh()


def folder_suppression(folder, on):
    """Suppress / Set to Resolved (components) or Suppress / Unsuppress (mates) for the folder's contents."""
    from . import asmfolder
    if asmfolder.is_component_folder(folder):
        for c in asmfolder.component_members(folder):
            set_suppression_state(c, "Suppressed" if on else "Resolved")
    else:
        for j in asmfolder.members(folder):
            if suppressed(j) != on:
                suppress(j, on)
    _refresh()


ICONS = {   # key: (catalog key whose icon it borrows, FreeCAD icon)
    "EditPart": ("EditComponent", "PartDesign_Body"),
    "QuickConfigurations": ("ConfigurationManager", "Spreadsheet"),
    "HideComponents": ("HideSelection", "Std_ToggleVisibility"),
    "ChangeTransparency": (None, "Std_ToggleTransparency"),
    "IsolateComponent": ("Isolate", "Std_ToggleVisibility"),
    "OpenPart": (None, "Std_Open"),
    "FixFloat": ("FixComponent", "Assembly_ToggleGrounded"),
    "ViewMates": ("Mate", "Assembly_CreateJointDistance"),
    "ComponentProperties": (None, "Std_DlgParameter"),
    "EditMate": ("Mate", "Assembly_CreateJointDistance"),
    "SuppressMate": (None, "Std_ToggleFreeze"),
    "FlipMate": (None, "Assembly_ToggleGrounded"),
    "ReplaceMate": ("Mate", "Assembly_CreateJointDistance"),
    "AddToNewFolder": (None, "folder"),
    "DissolveFolder": (None, "folder"),
    "SpeedPak": (None, "view-refresh"),
    "EditToolbox": (None, "Std_DlgParameter"),
    "EditSmartFastener": (None, "Std_DlgParameter"),
    "SelectUsingEnvelope": (None, "Std_SelBoundingBox"),
    "ShowHideUsingEnvelope": (None, "Std_ToggleVisibility"),
}


def _icon(shell, key):
    if key == "FlipMate":           # the mate pop-up's own Flip Mate Alignment icon
        try:
            from . import asmpm
            icon = asmpm.sw_icon("FlipAlignment")
            if not icon.isNull():
                return icon
        except Exception as _fw_err:
            _fw_log("asmmenu.py:1336", _fw_err)
    borrow, native = ICONS.get(key, (None, None))
    icon = QtGui.QIcon()
    if borrow and shell is not None:
        try:
            icon = shell.binding(borrow).icon()
        except Exception:
            icon = QtGui.QIcon()
    if icon.isNull() and native:
        if native.startswith("Assembly_"):
            from . import asmpm
            return asmpm._native_icon(native)
        for name in (native, "document-open" if key == "OpenPart" else None):
            if name and QtCore.QFile.exists(":/icons/%s.svg" % name):
                return QtGui.QIcon(":/icons/%s.svg" % name)     # (Gui.getIcon would post "Cannot find icon")
    return icon


MENU_ONLY = ("ReplaceMate", "AddToNewFolder", "ConfigureFeature", "ConfigureDimension", "SpeedPak", "EditToolbox", "SelectUsingEnvelope", "ShowHideUsingEnvelope")     # in the menu, not on the context toolbar (as SolidWorks)
MENU_ONLY = MENU_ONLY + ("EditSmartFastener",)


def row_entries(shell, target):
    """The context toolbar's buttons for a component or a mate."""
    from . import contextbar
    k = kind(target)
    items = component_items(target) if k == "component" else mate_items(target) if k == "mate" else []
    out = []
    for key, label, run, enabled in items:
        if k == "mate" and key in ("FlipMate", "ReplaceMate"):
            # rmbparity-1127: SolidWorks' mate icon row is Edit Feature, Suppress, Replace Mate Entities, Zoom to
            # Selection (read 11-19); Flip Mate Alignment is in the menu only
            if key == "FlipMate":
                continue
        elif key in MENU_ONLY:
            continue
        out.append(contextbar.Entry(key, label, _icon(shell, key), contextbar._tip(label, target.Label), run, enabled))
    if k == "component":
        entry = config_entry(shell, target)
        if entry is not None:
            out.append(entry)
    if k == "mate":
        try:        # SolidWorks' mate row ends with Zoom to Selection (holds read, Concentric1)
            zoom = contextbar._command_entry(shell, "ZoomSelection")
            if zoom is not None and all(e.key != "ZoomSelection" for e in out):
                out.append(zoom)
        except Exception as _fw_err:
            _fw_log("asmmenu.py:mate-zoom", _fw_err)
    return out


def is_feature_row(obj):
    """An assembly's own feature: a cut, hole, fillet, weld bead, belt, or a pattern of features or of components."""
    from . import asmcpattern, asmfeature
    return asmfeature.is_feature(obj) or asmcpattern.is_pattern(obj)


def feature_row(shell, feat):
    """The icon row of an assembly's own feature, as a part's feature has it: Edit Feature, Edit Sketch, Rollback and
    Zoom to Selection (fmmenu adds Suppress and Normal To)."""
    from . import asmevalpm, asmfeature, contextbar, rollbackbar
    out = []

    def add(key, label, icon, detail, run):
        out.append(contextbar.Entry(key, label, icon, contextbar._tip(label, detail), run))
    add("EditFeature", "Edit Feature", contextbar._feature_icon(feat), feat.Label, lambda: contextbar.edit_feature(feat))
    sketch = getattr(feat, "Profile", None)
    if sketch is not None and sketch.isDerivedFrom("Sketcher::SketchObject"):
        add("EditFeatureSketch", "Edit Sketch", shell.binding("EditSketch").icon(), sketch.Label,
            lambda: contextbar.edit_feature_sketch(sketch))
    if rollbackbar.can_roll_back(feat):
        add("Rollback", "Rollback", shell.binding("Rollback").icon(), "Roll back to before %s" % feat.Label,
            lambda: rollbackbar.roll_back_to(feat))
    solid = asmfeature.is_feature(feat) and not getattr(feat, "Suppressed", False) and asmfeature.tool(feat)
    if solid:
        add("ZoomSelection", "Zoom to Selection", shell.binding("ZoomSelection").icon(), feat.Label,
            lambda: asmevalpm.zoom_to([solid]))
    return out


def config_names(comp):
    from . import asmreplacecomp, asmcfginst
    try:
        doc = asmcfginst.source(comp).Document
        return list(asmreplacecomp.configurations(doc) or []), asmcfginst.configuration(comp)
    except Exception:
        return [], None


def _instance_config(comp, name):
    """A configuration for this instance only (SolidWorks' referenced configuration)."""
    from . import asmcfginst
    _text_prop(comp, REFCONFIG_PROP, "Referenced configuration")
    setattr(comp, REFCONFIG_PROP, name)
    return asmcfginst.set_configuration(comp, name)


def config_menu(comp, parent=None):
    """The context toolbar's configuration drop-down (Quick Configurations): the part's
    configurations, the shown one ticked; a pick shows it."""
    from . import asmreplacecomp
    names, now = config_names(comp)
    menu = QtWidgets.QMenu(parent or Gui.getMainWindow())
    menu.setObjectName("FW_QuickConfigurations")
    for n in names:
        a = menu.addAction(n)
        a.setCheckable(True)
        a.setChecked(n == now)
        a.triggered.connect(lambda _=False, n=n: _instance_config(comp, n))
    return menu


def config_entry(shell, comp):
    """Quick Configurations on the component's context toolbar (Customize > Toolbars can turn it off)."""
    from . import contextbar, asmrefopts
    if not asmrefopts.customize("QuickConfigurations"):
        return None
    names, now = config_names(comp)
    if len(names) < 2:
        return None         # one configuration: nothing to choose

    def run():
        b = _CONFIG_BUTTON[0] if _CONFIG_BUTTON else None
        try:
            at = b.mapToGlobal(QtCore.QPoint(0, b.height())) if b is not None and b.isVisible() else QtGui.QCursor.pos()
        except RuntimeError:
            at = QtGui.QCursor.pos()
        config_menu(comp).exec(at)
    entry = _config_entry_class()("QuickConfigurations", "Configurations", _icon(shell, "QuickConfigurations"),
                                  contextbar._tip("Configurations", "%s: %s" % (comp.Label, now)), run, True)
    entry.caption = now or ""
    entry.make = _config_button_class()
    return entry


_CONFIG_BUTTON = []
_CONFIG_CLASSES = {}


def _config_entry_class():
    """contextbar.Entry with the shown configuration's name and its own button."""
    if "entry" not in _CONFIG_CLASSES:
        from . import contextbar

        class ConfigEntry(contextbar.Entry):
            __slots__ = ("caption", "make")
        _CONFIG_CLASSES["entry"] = ConfigEntry
    return _CONFIG_CLASSES["entry"]


def _config_button_class():
    """The context toolbar's Quick Configurations: a drop-down showing the instance's configuration
    name (as SolidWorks' list), not an icon alone; a click opens the list under it."""
    if "button" not in _CONFIG_CLASSES:
        from . import contextbar, style

        class ConfigButton(contextbar.Button):
            def __init__(self, entry, parent):
                super().__init__(entry, parent)
                self.setObjectName("FW_QuickConfigurationsButton")
                self.caption = getattr(entry, "caption", "") or ""
                self.setAccessibleName("Configurations: %s" % self.caption)
                self.setFixedSize(int(round(self.row_width(contextbar.BUTTON[0]) * self.k)), self.height())
                _CONFIG_BUTTON[:] = [self]

            def row_width(self, w):
                fm = QtGui.QFontMetrics(self.font())
                text = fm.horizontalAdvance(self.caption) if hasattr(fm, "horizontalAdvance") else fm.width(self.caption)
                return int(w + 4 + text / max(self.k, 0.01) + 12)

            def paintEvent(self, event):
                painter = QtGui.QPainter(self)
                T = style.T
                if self.isDown():
                    painter.fillRect(self.rect(), QtGui.QColor(T.down))
                elif self.underMouse() and self.isEnabled():
                    painter.fillRect(self.rect(), QtGui.QColor(T.hover))
                s = self._icon_size
                h = self.height()
                icon_rect = QtCore.QRect(int(3 * self.k), (h - s) // 2, s, s)
                if self._icon is not None and not self._icon.isNull():
                    style.paint_icon(painter, self._icon, icon_rect, QtCore.Qt.AlignCenter,
                                     QtGui.QIcon.Normal if self.isEnabled() else QtGui.QIcon.Disabled)
                painter.setPen(QtGui.QColor(T.text))
                x = icon_rect.right() + int(4 * self.k)
                arrow = int(10 * self.k)
                painter.drawText(QtCore.QRect(x, 0, self.width() - x - arrow, h),
                                 int(QtCore.Qt.AlignVCenter | QtCore.Qt.AlignLeft), self.caption)
                cx, cy = self.width() - arrow // 2 - int(2 * self.k), h // 2
                d = max(2, int(3 * self.k))
                painter.setBrush(QtGui.QColor(T.text))
                painter.setPen(QtCore.Qt.NoPen)
                painter.drawPolygon(QtGui.QPolygon([QtCore.QPoint(cx - d, cy - d // 2), QtCore.QPoint(cx + d, cy - d // 2),
                                                    QtCore.QPoint(cx, cy + d)]))
                painter.end()
        _CONFIG_CLASSES["button"] = ConfigButton
    return _CONFIG_CLASSES["button"]


def menu_entries(original, shell, target, view):
    """fmmenu.entries for the assembly's rows."""
    from . import fmmenu
    k = kind(target)
    if k == "assembly":
        items = original(shell, target.Document, view)
        # rmbtop-1127: SolidWorks' top assembly row has Top Level Transparency and Purge Unused Features (read 11-19);
        # its Appearances is on the icon row
        drop = ("Material", "Appearance")
        out = []
        for key, label, run, enabled in items:
            if key is None:
                label = "Assembly (%s)" % target.Document.Label
            if key in drop:
                continue
            if key == "Purge":       # rmbtop-1127: only when there is something to purge (no dead rows)
                enabled = enabled and bool(fmmenu.unused_features(target.Document))
            out.append((key, label, run, enabled))
        return out
    if k == "matesfolder":
        doc = target.Document
        return mates_folder_items(shell, target, view)
    if k == "explodedview":
        from . import asmexpanim
        rest = [i for i in original(shell, target, view) if i[0] not in (None, "Suppress", "Properties")]
        return [(None, "Exploded View (%s)" % target.Label, None, False)] + asmexpanim.view_items(target) + \
            [("-", None, None, False)] + rest
    if k == "explodestep":
        from . import asmexplode, asmexpanim
        ev = asmexplode.view_of_step(target)
        rest = [i for i in original(shell, target, view) if i[0] not in (None, "Delete", "Suppress", "Properties", "Edit", "EditFeature")]
        anim = [i for i in asmexpanim.view_items(ev) if i[0] in ("ExplodeView", "AnimateExplode", "AnimateCollapse")]
        return [(None, "Explode Step (%s)" % target.Label, None, False),
                ("EditStep", "Edit Step", lambda: asmexplode.edit_step(target), True),
                ("DeleteStep", "Delete Step", lambda: asmexplode.delete_step(target), True),
                ("-", None, None, False)] + anim + ([("-", None, None, False)] + rest if rest else [])
    if k == "viewgroup":
        from . import asmexplcfg
        return [(None, "Exploded Views", None, False),
                ("NewExplodedView", "New Exploded View...",
                 lambda: asmexplcfg.new_exploded_view(ac.assembly_of(target.Document)), True),
                ("-", None, None, False)] + _tree_only(original(shell, target, view))
    if k == "fixedrow":
        comp = target.ObjectToGround
        asm = ac.assembly_of(target.Document)
        return [(None, "Fixed (%s)" % comp.Label, None, False),
                ("Float", "Float", lambda: (ac.float_(asm, comp), _refresh()), True),
                ("SelectComponent", "Select Component", lambda: _select(comp), True),
                ("-", None, None, False)] + _tree_only(original(shell, target, view))
    if k == "matefolder_sub":
        return [(None, "Folder (%s)" % target.Label, None, False)] + folder_items(target) + [
            ("-", None, None, False)] + [i for i in original(shell, target, view)
                                         if i[0] not in (None, "Delete", "Suppress", "Properties")]
    items = original(shell, target, view)       # the feature menu with the heading below
    own = component_items(target) if k == "component" else mate_items(target)
    if k == "component":
        own = own + [("DeleteComponent", "Delete", lambda: delete(target), True)]
    else:
        own = own + [("DeleteMate", "Delete", lambda: confirm_delete([target]), True)]
    out = []
    for item in items:
        key = item[0]
        if key in ("Delete", "Suppress") or (key == "Properties" and k == "component"):
            continue        # theirs, for a feature; the component's and mate's own are above
                            # (a mate keeps the feature's Properties...: SolidWorks lists it, holds read)
        if key is None:
            out.append((None, ("Component (%s)" if k == "component" else "Mate (%s)")
                        % target.Label.split(" (")[0], None, False))
            out.extend(own)
            continue
        out.append(item)
    if k != "component":
        out = sw_mate_row(target, out)
    return out


MATE_ORDER = ("LockRotation", "Flip Mate Alignment", "Parent/Child...", "Delete", "Add to New Folder", "Properties...",
              "Isolate", "Configure Feature", "Add to Favorites", "Comment", "Go To...", "Create New Folder",
              "Collapse Items", "Rename tree item", "Hide/Show Tree Items...", "Customize Menu")


def toggle_lock(joint):
    """Concentric's Lock Rotation from the mate's right-click (SolidWorks 2024 read 11-07)."""
    asm = assembly_of(joint)
    on = not bool(getattr(joint, ac.LOCK_PROP, False))
    asm.Document.openTransaction("Lock Rotation")
    try:
        ac.change_mate(asm, joint, "Concentric", None, lock_rotation=on, editing=True)
    finally:
        asm.Document.commitTransaction()
    _refresh()


def sw_mate_row(joint, items):
    """SolidWorks' mate row menu: "Feature (Concentric1)", the full form in its order (Edit Feature and
    Suppress live on the icon row)."""
    by = {}
    for it in items:
        if it[0] in (None, "-") or not it[1]:
            continue
        label = it[1].replace("&", "")
        label = {"Delete...": "Delete", "Properties": "Properties...",
                 "Feature Properties...": "Properties..."}.get(label, label)
        if label.startswith("Comment"):
            label = "Comment"
        if label == "Properties...":
            it = (it[0], label) + tuple(it[2:])        # SolidWorks words it Properties... on a mate
        by.setdefault(label, it)
    out = [(None, "Feature (%s)" % joint.Label.split(" (")[0], None, False)]
    for name in MATE_ORDER:
        if name == "Isolate":
            # SolidWorks' mate row Isolate (holds read): the two components the mate holds
            comps = mate_components(joint)
            if comps:
                out.append(("IsolateMate", "Isolate", lambda: _isolate_comps(comps), True))
            continue
        if name == "LockRotation":
            if ac.mate_type(joint) == "Concentric":
                out.append(("LockRotation", "Unlock Rotation" if getattr(joint, ac.LOCK_PROP, False) else "Lock Rotation",
                            lambda: toggle_lock(joint), not suppressed(joint)))
            continue
        it = by.get(name)
        if it is None and name == "Create New Folder":
            asm = assembly_of(joint)
            if asm is not None:
                from . import asmfolder
                it = ("NewFolder", "Create New Folder", lambda: asmfolder.create_new_folder(asm), True)
        if it is not None:
            out.append(it)
    return out


def mate_components(joint):
    """The components a mate's two references are on."""
    asm = assembly_of(joint)
    out = []
    for prop in ("Reference1", "Reference2"):
        ref = getattr(joint, prop, None)
        if not ref or asm is None:
            continue
        try:
            c = ac._part_of(asm, ref)
        except Exception:
            c = ref[0]
        if c is not None and is_component(c) and c not in out:
            out.append(c)
    return out


def _isolate_comps(comps):
    from . import asmisolate
    return asmisolate.isolate(list(comps))


def lock_all(asm):
    """The Mates folder's Lock Rotation: every concentric mate locked (or all unlocked when they all are)."""
    conc = [j for j in ac.mates(asm) if ac.mate_type(j) == "Concentric" and not suppressed(j)]
    if not conc:
        return False
    on = not all(getattr(j, ac.LOCK_PROP, False) for j in conc)
    asm.Document.openTransaction("Lock Rotation")
    try:
        for j in conc:
            ac.change_mate(asm, j, "Concentric", None, lock_rotation=on, editing=True)
    finally:
        asm.Document.commitTransaction()
    _refresh()
    return on


def group_by_type(asm):
    """Group Mates > By Mate Type: one mate folder per mate type."""
    from . import asmfolder
    groups = {}
    for j in ac.mates(asm):
        if asmfolder.folder_of(j) is None:
            groups.setdefault(ac.mate_type(j) or "Mate", []).append(j)
    made = []
    for typ, js in sorted(groups.items()):
        f = asmfolder.make_folder(asm, js)
        if f is not None:
            f.Label = "%s Mates" % typ
            made.append(f)
    _refresh()
    return made


def ungroup_all(asm):
    from . import asmfolder
    for f in list(asmfolder.folders(asm)):
        asmfolder.dissolve(f)
    _refresh()


def _isolate_all(asm):
    from . import asmisolate
    return asmisolate.isolate(list(ac.components(asm)))


def mates_folder_items(shell, target, view):
    """SolidWorks 2024's Mates folder menu (no icon rows)."""
    from . import fmmenu, asmfolder
    doc = target.Document
    asm = assembly_of(target) or ac.assembly_of(doc)
    mates = ac.mates(asm) if asm is not None else []
    conc = [j for j in mates if ac.mate_type(j) == "Concentric"]
    def group_menu(m):
        a = m.addAction("By Mate Type")
        a.triggered.connect(lambda: group_by_type(asm))
        if asmfolder.folders(asm):       # only when there is a group to undo (nothing greyed, pkg208)
            b = m.addAction("Ungroup All")
            b.triggered.connect(lambda: ungroup_all(asm))
    from . import asmautorepair as ar
    bad = ar.broken(asm) if asm is not None else []
    rows = [(None, "Mates", None, False),
            ("EditFeatures", "Edit Features", lambda: edit_mate(mates[0]), bool(mates))]
    if bad:
        rows.append(("AutoRepair", "Auto Repair", lambda: ar.auto_repair(asm), True))
    return rows + [
            ("ParentChild", "Parent/Child...", lambda: fmmenu.parent_child(target), True),
            ("LockRotation", "Lock Rotation", lambda: lock_all(asm), bool(conc)),
            ("GroupMates", "Group Mates", fmmenu.Sub(group_menu), bool(mates)),
            ("Comment", "Comment", fmmenu.Sub(lambda m: fmmenu._comment_menu(m, shell, target, doc)), True),
            ("-", None, None, False),
            ("Isolate", "Isolate", lambda: _isolate_all(asm), bool(mates)),
            ("GoTo", "Go To...", lambda: fmmenu.go_to(view, doc), True),
            ("NewFolder", "Create New Folder", lambda: asmfolder.create_new_folder(asm), True),
        ] + _folder_tail(view, target) + [
            ("-", None, None, False),
            ("Customize", "Customize Menu", None, True)]


def _folder_tail(view, target):
    """The Mates folder's last rows. SolidWorks 2024 (read 9c, an assembly with no mates yet): Rename tree item,
    Hide/Show Tree Items..., Collapse Items (FreeWorks had Collapse Items first). Switch Mod/FreeWorks
    MatesFolderOrderSW; off = the old order."""
    from . import fmmenu
    rows = {"Collapse": ("Collapse", "Collapse Items", lambda: fmmenu.collapse(view), True),
            "Rename": ("Rename", "Rename tree item", lambda: fmmenu.rename(view, target), True),
            "TreeItems": ("TreeItems", "Hide/Show Tree Items...", fmmenu.tree_items, True)}
    try:
        sw = App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("MatesFolderOrderSW", True)
    except Exception:
        sw = True
    order = ("Rename", "TreeItems", "Collapse") if sw else ("Collapse", "Rename", "TreeItems")
    return [rows[k] for k in order]


# ----------------------------------------------------------------------------- top assembly row (rmbtop-1127)
def top_items(asm):
    """SolidWorks 2024's top assembly row (read 11-19), the rows FreeWorks can act on: Isolate, Show with
    Dependents, Component Display >, Reference Geometry Display >, Insert New Subassembly. Each is left out when
    there is nothing for it to do (no dead rows)."""
    from . import fmmenu, asmcomp
    comps = list(ac.components(asm)) if asm is not None else []
    hidden = [c for c in comps if c.ViewObject is not None and not shown(c)]
    out = [("Isolate", "Isolate", lambda: _top_isolate(comps), bool(comps)),
           ("ShowWithDependents", "Show with Dependents", lambda: _top_show(asm, hidden), bool(hidden))]

    def display_menu(m):
        for name, _style in asmcomp.DISPLAYS:
            a = m.addAction(name)
            a.triggered.connect(lambda _c=False, n=name: _in_transaction(asm.Document, "Component Display",
                                lambda: [asmcomp.component_display(c, n) for c in comps]))
    out.append(("ComponentDisplay", "Component Display", fmmenu.Sub(display_menu), bool(comps)))
    try:
        from . import asmviewmenu
        _origin, groups = asmviewmenu._ref_groups(asm)
        out.append(("RefGeometryDisplay", "Reference Geometry Display",
                    fmmenu.Sub(lambda m: asmviewmenu.fill_reference_geometry(m, asm)), bool(groups)))
    except Exception as _fw_err:
        _fw_log("asmmenu.py:top ref geometry", _fw_err)

    def new_sub():
        from . import asmmenubar
        _in_transaction(asm.Document, "Insert New Subassembly", lambda: asmmenubar.new_assembly(asm))
        _refresh()
    out.append(("InsertNewSubassembly", "Insert New Subassembly", new_sub, asm is not None))
    try:        # asmtop-1127 (Menus): Speedpak Options >, Unload Hidden Components, Edit Component References...
        from . import asmtoprows
        out += asmtoprows.items(asm)
    except Exception as _fw_err:
        _fw_log("asmmenu.py:top rows", _fw_err)
    return out


def _top_isolate(comps):
    from . import asmisolate
    asmisolate.isolate(comps)


def _top_show(asm, hidden):
    def go():
        for c in hidden:
            c.ViewObject.Visibility = True
    _in_transaction(asm.Document, "Show with Dependents", go)


def top_row(shell, target, entries):
    """The top assembly row's icon box (read 11-19): Open Drawing, Hide Components, Top Level Transparency, Mate /
    Zoom to Selection, Appearances, Dynamic Reference Visualization (Parent), (Child)."""
    from . import contextbar
    asm = ac.assembly_of(target.Document)
    comps = list(ac.components(asm)) if asm is not None else []
    by = {e.key: e for e in entries}
    seen = [c for c in comps if shown(c)]

    def hide_all():
        on = not seen
        def go():
            for c in comps:
                if c.ViewObject is not None:
                    c.ViewObject.Visibility = on
        _in_transaction(target.Document, "Hide Components", go)
    extra = {}
    if comps:
        label = "Hide Components" if seen else "Show Components"
        extra["HideComponents"] = contextbar.Entry("HideComponents", label, _icon(shell, "HideComponents"),
                                                   contextbar._tip(label, target.Label), hide_all)
        extra["MateComponent"] = contextbar.Entry("MateComponent", "Mate", _icon(shell, "ViewMates"),
                                                  contextbar._tip("Mate", target.Label),
                                                  lambda: Gui.runCommand("SWStyle_Mate", 0))
    order = ("OpenDrawing", "HideComponents", "TopLevelTransparency", "MateComponent",
             "ZoomSelection", "EditAppearance", "DynamicReferenceParent", "DynamicReferenceChild")
    out = [by.get(k) or extra.get(k) for k in order]
    out = [e for e in out if e is not None]
    return out + [e for e in entries if e.key not in order]


# ----------------------------------------------------------------------------- hooks
def picked_component():
    """The component under the current pick in the graphics area (unresolved selection), or None."""
    try:
        sels = Gui.Selection.getSelectionEx("", 0)
    except Exception:
        return None
    if len(sels) != 1:
        return None
    sel = sels[0]
    asm = ac.assembly_of(sel.Object.Document)
    if asm is None:
        return None
    if sel.Object in ac.components(asm) and not sel.SubElementNames:
        return sel.Object
    subs = [s for s in sel.SubElementNames if s]
    if len(subs) != 1:
        return None
    try:        # a subassembly's plane, axis or Origin: its own toolbar, not the subassembly's
        last = sel.Object.getSubObjectList(subs[0])[-1]
        if last.TypeId in ("App::Plane", "App::Line", "App::Point", "App::Origin") and last.Document is asm.Document:
            return None
    except Exception as _fw_err:
        _fw_log("asmmenu.py:picked plane", _fw_err)
    ref = ac.reference(asm, sel.Object, subs[0]) if sel.Object is asm else None
    if ref is not None:
        return ref[0]
    first = subs[0].split(".")[0]
    obj = asm.Document.getObject(first)
    return obj if obj in ac.components(asm) else None


def install():
    from . import fmmenu, fmtree, contextbar
    try:
        install_delete()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: assembly Delete: %s\n" % error)
    if getattr(fmmenu, "_fw_asm_menu", False):
        return
    original_entries = fmmenu.entries
    original_kind = fmmenu.kind_of

    def entries(shell, target, view=None, *more, **named):
        # *more, **named: whatever fmmenu adds later reaches its own entries untouched
        if kind(target) is not None:
            try:
                return menu_entries(lambda sh, t, v: original_entries(sh, t, v, *more, **named), shell, target, view)
            except Exception as error:
                App.Console.PrintWarning("FreeCAD: assembly menu: %s\n" % error)
        return original_entries(shell, target, view, *more, **named)

    def kind_of(target, *more, **named):
        k = kind(target)
        if k == "assembly":
            return "part"           # the top row: no toolbar row of a feature
        if k in ("explodedview", "viewgroup", "fixedrow"):
            return original_kind(target, *more, **named)
        return k or original_kind(target, *more, **named)

    original_heading = fmmenu.heading

    def heading(target):
        from . import asmui
        own = asmui.sub_origin_name(target) if hasattr(target, "TypeId") else None
        return "Feature (%s)" % own if own else original_heading(target)

    fmmenu.entries = entries
    fmmenu.kind_of = kind_of
    fmmenu.heading = heading

    original_part_entries = contextbar.part_entries

    def part_entries(shell, obj, sub, *more, **named):
        if kind(obj) in ("component", "mate"):
            return row_entries(shell, obj)
        if not sub and is_feature_row(obj):
            return feature_row(shell, obj)
        return original_part_entries(shell, obj, sub, *more, **named)

    contextbar.part_entries = part_entries

    original_for_selection = contextbar.entries_for_selection

    def entries_for_selection(shell, *more, **named):
        try:
            if contextbar.sketch_in_edit() is None and not contextbar.dialog_open() \
                    and not contextbar.tool_running(shell):
                comp = picked_component()
                if comp is not None:
                    return "part", row_entries(shell, comp)
        except Exception as error:
            App.Console.PrintLog("FreeCAD: component toolbar: %s\n" % error)
        return original_for_selection(shell, *more, **named)

    contextbar.entries_for_selection = entries_for_selection

    original_object = fmtree._object

    def _object(doc, text, *more, **named):
        found = original_object(doc, text, *more, **named)
        if found is None and text and " (" in str(text):
            found = original_object(doc, str(text).split(" (")[0])     # a mate row: "Concentric1 (A,B)"
        return found

    fmtree._object = _object
    fmmenu._fw_asm_menu = True
