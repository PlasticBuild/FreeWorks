# SPDX-License-Identifier: LGPL-2.1-or-later
"""The component commands of SolidWorks' assembly right-click menus (screen read 2, A1 and A2),
in Python: Open Part in Position, Open Drawing, Suppress / Set to Resolved, Temporary Fix/Group,
Form New Subassembly, Make Independent, Component Display, Set to Lightweight, Reload and
Replace Components.

The menus themselves are built by the right-click menus (rcmenus); they take these entries from
asmmenu.sw_component_items and asmmenu.sw_component_rows."""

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
import shutil

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtWidgets

from . import asmcore as ac, viewpixel

SUPPRESS_PROP = "FwComponentSuppressed"     # the component is suppressed (SolidWorks' Suppress)
SUPPRESSED_MATES_PROP = "FwSuppressedWith"  # the mates its suppression suppressed
TEMP_PROP = "FwTemporaryFix"                # a fix or group joint made by Temporary Fix/Group
LIGHT_PROP = "FwLightweight"
DISPLAY_PROP = "FwComponentDisplay"

DISPLAYS = (("Wireframe", "Wireframe"), ("Hidden Lines Visible", "Wireframe"),
            ("Hidden Lines Removed", "Flat Lines"), ("Shaded With Edges", "Flat Lines"),
            ("Shaded", "Shaded"), ("Default Display", None))


def _asm(comp):
    return ac.assembly_of(comp.Document)


def _tell(title, text):
    if App.GuiUp:
        box = QtWidgets.QMessageBox(QtWidgets.QMessageBox.Information, title, text,
                                    QtWidgets.QMessageBox.Ok, Gui.getMainWindow())
        box.setObjectName("FW_ComponentMessage")
        box.setAttribute(QtCore.Qt.WA_DeleteOnClose)
        box.open()          # window modal, as SolidWorks' message; the caller goes on
    App.Console.PrintMessage("%s: %s\n" % (title, text))


def _transaction(doc, name, run):
    doc.openTransaction(name)
    try:
        return run()
    finally:
        doc.commitTransaction()
        _refresh()


def _refresh():
    try:
        from . import asmui
        asmui.refresh()
    except Exception as _fw_err:
        _fw_log("asmcomp.py:69", _fw_err)


def part_document(comp):
    from . import asmmenu
    return asmmenu.part_document(comp)


# ----------------------------------------------------------------------------- Open Part in Position
def camera_for_part(asm_rotation, comp_rotation):
    """The part window's camera turn that shows the part as it sits in the assembly."""
    return comp_rotation.inverted().multiply(asm_rotation)


def open_part_in_position(comp):
    """The part opens in its own window, turned as it shows in the assembly."""
    from . import asmmenu
    try:
        cam = Gui.ActiveDocument.ActiveView.getCameraOrientation()
    except Exception:
        cam = None
    rot = ac_global_rotation(comp)
    if not asmmenu.open_part(comp):
        return False
    if cam is not None:
        try:
            view = Gui.ActiveDocument.ActiveView
            view.setCameraOrientation(camera_for_part(cam, rot))
            viewpixel.fit_active()
        except Exception as error:
            App.Console.PrintLog("FreeCAD: open part in position: %s\n" % error)
    return True


def ac_global_rotation(comp):
    try:
        from . import asmexplode
        return asmexplode.gplacement(comp).Rotation
    except Exception:
        return comp.Placement.Rotation


# ----------------------------------------------------------------------------- Open Drawing
def drawing_files(path):
    """Drawings next to a part file that show it: <name>.FCStd siblings holding a TechDraw page
    whose views use the part's file (first the ones named after the part)."""
    import zipfile
    if not path:
        return []
    folder, stem = os.path.dirname(path), os.path.splitext(os.path.basename(path))[0]
    out = []
    try:
        names = sorted(os.listdir(folder), key=lambda n: (not n.lower().startswith(stem.lower()), n.lower()))
    except OSError:
        return []
    for n in names:
        full = os.path.join(folder, n)
        if not n.lower().endswith(".fcstd") or os.path.normcase(full) == os.path.normcase(path):
            continue
        try:
            with zipfile.ZipFile(full) as z:
                xml = z.read("Document.xml").decode("utf-8", "replace")
        except Exception:
            continue
        if "TechDraw::DrawPage" in xml and os.path.basename(path) in xml:
            out.append(full)
    return out


def open_drawing(comp):
    """The drawing of the component's part, opened; SolidWorks says so when there is none."""
    doc = part_document(comp)
    if doc is None:
        doc = comp.getLinkedObject(True).Document if hasattr(comp, "getLinkedObject") else None
    files = drawing_files(getattr(doc, "FileName", "") or "")
    if not files:
        _tell("Open Drawing", "Cannot locate the drawing of %s." % ac.part_name(comp))
        return None
    path = files[0]
    for d in App.listDocuments().values():
        if os.path.normcase(d.FileName or "") == os.path.normcase(path):
            if App.GuiUp:
                Gui.setActiveDocument(d.Name)
            return d
    return App.openDocument(path)


# ----------------------------------------------------------------------------- Suppress / Set to Resolved
def is_suppressed(comp):
    return bool(getattr(comp, SUPPRESS_PROP, False))


def suppress(comp, on=True, solve=None):
    """Suppress: the component leaves the view, its mates stop holding; Set to Resolved brings
    both back. Only Set to Resolved solves (solve=None): taking mates away leaves every other mate
    holding, and a full solve of a 300-part assembly per suppressed component took seconds."""
    from . import asmmenu
    asm = _asm(comp)
    if on == is_suppressed(comp):
        return False
    if not hasattr(comp, SUPPRESS_PROP):
        comp.addProperty("App::PropertyBool", SUPPRESS_PROP, "FreeCAD", "Suppressed component")
        comp.setEditorMode(SUPPRESS_PROP, 2)
        comp.addProperty("App::PropertyStringList", SUPPRESSED_MATES_PROP, "FreeCAD", "Mates suppressed with it")
        comp.setEditorMode(SUPPRESSED_MATES_PROP, 2)
    if on:
        mates = [j for j in asmmenu.mates_of(comp) if not getattr(j, "Suppressed", False)]
        for j in mates:
            j.Suppressed = True
        setattr(comp, SUPPRESSED_MATES_PROP, [j.Name for j in mates])
        setattr(comp, SUPPRESS_PROP, True)
        if comp.ViewObject is not None:
            comp.ViewObject.Visibility = False
        else:
            comp.Visibility = False
    else:
        for name in getattr(comp, SUPPRESSED_MATES_PROP, []) or []:
            j = comp.Document.getObject(name)
            if j is not None and not asmmenu.suppressed(j):
                j.Suppressed = False
        setattr(comp, SUPPRESSED_MATES_PROP, [])
        setattr(comp, SUPPRESS_PROP, False)
        if comp.ViewObject is not None:
            comp.ViewObject.Visibility = True
        else:
            comp.Visibility = True
        from . import asmhealth
        asmhealth.ask_again(comp)
    _with_seed(asm, comp, on)
    if (not on) if solve is None else solve:
        ac.solve(asm)
    return True


WITH_SEED_PROP = "FwSuppressedWithSeed"


# ------------------------------------------------- suppressed inside a subassembly
INSIDE_PROP = "FwSuppressedInside"      # on an assembly's copy of a subassembly's component: suppressed over there


def _suppressed_inside(comp, sub):
    """The component of the subassembly's own file that this copy in the instance sub stands for is suppressed there (in
    the configuration the instance shows), or in a file between the two."""
    from . import asmcfginst, asmsubcut, configmanager, configs
    src = asmsubcut.component(comp)             # (a cut one links its cut body)
    if src is None or src.TypeId not in ("App::Link", "Assembly::AssemblyLink"):
        return False
    name, seen = "", []
    while sub is not None and sub not in seen and sub.TypeId == "Assembly::AssemblyLink":
        name = name or getattr(sub, asmcfginst.PROP, "")
        seen.append(sub)
        sub = sub.LinkedObject
        # a copy links the lowest file's component itself: the one a file between has of it is asked too
        if getattr(sub, "TypeId", "") == "Assembly::AssemblyLink" and \
                any(is_suppressed(c) for c in sub.Group if asmsubcut.component(c) == src):
            return True
    if name and sub is not None and sub.Document == src.Document:
        t = configmanager.table(src.Document)
        if t is not None and name in t.names():
            v = configs.cell_value(t, configs.alias_of(src, configs.COMP, t=t), name)
            if v is not None:
                return v.strip() in ("1", "1.0")
    return is_suppressed(src)


def mark_inside(comp, on):
    """comp is out of view because it is suppressed in the subassembly: it comes back when that ends."""
    if bool(getattr(comp, INSIDE_PROP, False)) == bool(on):
        return
    if not hasattr(comp, INSIDE_PROP):
        comp.addProperty("App::PropertyBool", INSIDE_PROP, "FreeCAD", "Suppressed in the subassembly's file")
        comp.setEditorMode(INSIDE_PROP, 2)
    setattr(comp, INSIDE_PROP, bool(on))


def follow_inside(doc):
    """A component suppressed in a subassembly's own file is out of every assembly that uses it, as in SolidWorks: its
    copy there stayed in view, in the exported files, the drawings and the mass. Back when it is set to resolved.
    True when something changed."""
    changed = False
    for sub in doc.findObjects("Assembly::AssemblyLink"):
        for comp in sub.Group:
            if comp.TypeId not in ("App::Link", "Assembly::AssemblyLink"):
                continue
            on = _suppressed_inside(comp, sub)
            if not (comp.Visibility if on else getattr(comp, INSIDE_PROP, False)):
                continue            # already out of view, also one that was hidden here: it stays hidden after it
            mark_inside(comp, on)
            if on or not is_suppressed(comp):       # (one suppressed in this assembly too stays out)
                (comp if comp.ViewObject is None else comp.ViewObject).Visibility = not on
            changed = True
    return changed


class _InsideWatch:
    """Suppress, Set to Resolved, Undo and Redo of them in one file, and a subassembly read again: the assemblies that are
    open follow once the step is over (no Undo step of their own). A suppressed component that is shown by itself
    (Toggle Visibility, Show Selection) goes out of view again: it stood in the picture and in every exported file,
    but not in the mass."""

    def __init__(self):
        self.due = False
        self.shown = []

    def slotChangedObject(self, obj, prop):
        if prop == "Visibility" and (is_suppressed(obj) or getattr(obj, INSIDE_PROP, False)) and obj.Visibility \
                and not obj.Document.Restoring:
            self.shown.append((obj.Document.Name, obj.Name))
            self.later()
        if prop in (SUPPRESS_PROP, "FwConfiguration"):       # (asmcfginst.PROP: the configuration an instance shows)
            self.later()

    def slotRecomputedObject(self, obj):
        if obj.TypeId == "Assembly::AssemblyLink":
            self.later()

    def later(self):
        if not self.due:
            self.due = True
            QtCore.QTimer.singleShot(0, self.follow)

    def _hide_again(self):
        """After the step, not in it: an Undo of Suppress shows the component first and takes the mark off next."""
        shown, self.shown = self.shown, []
        for name, comp in shown:
            doc = App.listDocuments().get(name)
            comp = doc.getObject(comp) if doc is not None else None
            if comp is None or not comp.Visibility or not is_suppressed(comp):
                continue
            (comp if comp.ViewObject is None else comp.ViewObject).Visibility = False
            Gui.getMainWindow().statusBar().showMessage(
                "%s is suppressed. Use Set to Resolved to bring it back." % comp.Label, 6000)

    def follow(self):
        self.due = False
        try:
            self._hide_again()
        except Exception as _fw_err:
            _fw_log("asmcomp.py:suppressed shown", _fw_err)
        for doc in list(App.listDocuments().values()):
            try:
                follow_inside(doc)
            except Exception as _fw_err:
                _fw_log("asmcomp.py:suppressed inside", _fw_err)


_inside = None


def watch_inside():
    global _inside
    if _inside is None:
        _inside = _InsideWatch()
        App.addDocumentObserver(_inside)


def _with_seed(asm, comp, on):
    """rv32: a component pattern's seed suppressed takes its instances with it, as SolidWorks does
    (an instance depends on its seed); Set to Resolved on the seed brings back those it took, not
    an instance suppressed on its own before."""
    try:
        from . import asmcpattern as cp
        if on:
            took = []
            for feat in cp.patterns(asm):
                for link in cp.instances(feat):
                    if getattr(link, cp.SEED_PROP, None) is comp and not is_suppressed(link):
                        suppress(link, True, solve=False)
                        took.append(link.Name)
            if took:
                if not hasattr(comp, WITH_SEED_PROP):
                    comp.addProperty("App::PropertyStringList", WITH_SEED_PROP, "FreeCAD", "Pattern instances suppressed with it")
                    comp.setEditorMode(WITH_SEED_PROP, 2)
                setattr(comp, WITH_SEED_PROP, took)
        else:
            for name in getattr(comp, WITH_SEED_PROP, []) or []:
                link = comp.Document.getObject(name)
                if link is not None:
                    suppress(link, False, solve=False)
            if getattr(comp, WITH_SEED_PROP, None):
                setattr(comp, WITH_SEED_PROP, [])
    except Exception as _fw_err:
        _fw_log("asmcomp.py:with seed", _fw_err)


# ----------------------------------------------------------------------------- Temporary Fix/Group
def temporary_joints(asm):
    return [j for j in ac.joint_items(asm) if getattr(j, TEMP_PROP, False)]


def is_temporary(comp):
    asm = _asm(comp)
    for j in temporary_joints(asm):
        if getattr(j, "ObjectToGround", None) is comp:
            return True
        for r in (getattr(j, "Reference1", None), getattr(j, "Reference2", None)):
            if r and r[0] is comp:
                return True
    return False


def _element(comp):
    shape = comp.Shape
    return "Face1" if shape.Faces else "Edge1" if shape.Edges else "Vertex1"


def _mark_temp(joint):
    joint.addProperty("App::PropertyBool", TEMP_PROP, "FreeCAD", "Temporary Fix/Group")
    joint.setEditorMode(TEMP_PROP, 2)
    setattr(joint, TEMP_PROP, True)


def temporary_fix(asm, comps):
    """One component: fixed where it is. Several: they move as one group (the first holds the
    others), until Release Temporary Fix/Group or a rebuild."""
    comps = [c for c in comps if c is not None]
    if not comps:
        return []
    made = []
    if len(comps) == 1:
        c = comps[0]
        if c in ac.grounded(asm):
            return []
        j = ac.fix(asm, c)
        j.Label = "Temporary Fix (%s)" % c.Label
        _mark_temp(j)
        made.append(j)
    else:
        first = comps[0]
        for other in comps[1:]:
            j = ac.add_mate(asm, "Lock", (first, _element(first)), (other, _element(other)))
            if j is not None:
                j.Label = "Temporary Group (%s,%s)" % (first.Label, other.Label)
                _mark_temp(j)
                made.append(j)
    ac.solve(asm)
    return made


def release_temporary(asm):
    gone = 0
    for j in temporary_joints(asm):
        asm.Document.removeObject(j.Name)
        gone += 1
    if gone:
        ac.solve(asm)
    return gone


# ----------------------------------------------------------------------------- Form New Subassembly
def _next_assembly_name(folder):
    n = 1
    while os.path.exists(os.path.join(folder, "Assem%d.FCStd" % n)) or \
            any(d.Label == "Assem%d" % n for d in App.listDocuments().values()):
        n += 1
    return "Assem%d" % n


def _offsets_of(j):
    """A mate's own offsets (a Hinge's coincident planes, a mate made on a face away from its
    edge) with the element each goes with, to be put on the mate made again."""
    try:
        o1, o2 = App.Placement(j.Offset1), App.Placement(j.Offset2)
        e1, e2 = j.Reference1[1][0].split(".")[-1], j.Reference2[1][0].split(".")[-1]
    except Exception:
        return None
    from . import asmmisalign
    if asmmisalign.shifted(j):          # its part of the misalignment is worked out again
        o1.Base = o2.Base = App.Vector()
    if o1.isIdentity() and o2.isIdentity():
        return None
    return (o1, e1), (o2, e2)


def _keep_offsets(made, offsets):
    """The offsets of the mate made again: the same element keeps the same offset (the new mate
    can name its two picks the other way round)."""
    if made is None or offsets is None:
        return False
    (o1, e1), (o2, e2) = offsets
    try:
        n1 = made.Reference1[1][0].split(".")[-1]
    except Exception:
        return False
    if n1 != e1 and n1 == e2:
        o1, o2 = o2, o1
    try:
        if made.Offset1 == o1 and made.Offset2 == o2:
            return False
        made.Offset1, made.Offset2 = o1, o2
        made.Proxy.updateJCSPlacements(made)
    except Exception as error:
        App.Console.PrintLog("FreeCAD: form new subassembly, offsets of %s: %s\n" % (made.Label, error))
        return False
    return True


def _virtual_name(doc):
    """Assem<n> for a new virtual subassembly: not a file beside the assembly, an open document
    or another virtual subassembly of this one."""
    folder = os.path.dirname(doc.FileName or "") or App.getUserAppDataDir()
    taken = {o.Label.split("^")[0] for o in doc.Objects if o.TypeId == "Assembly::AssemblyObject"}
    n = 1
    while "Assem%d" % n in taken or os.path.exists(os.path.join(folder, "Assem%d.FCStd" % n)) or \
            any(d.Label == "Assem%d" % n for d in App.listDocuments().values()):
        n += 1
    return "Assem%d" % n


def virtual_assembly(doc):
    """A new empty assembly kept inside doc (SolidWorks' virtual subassembly [Assem1^Top]),
    not shown on its own: the subassembly component shows it."""
    name = _virtual_name(doc)
    sub = doc.addObject("Assembly::AssemblyObject", "Assembly")
    sub.Type = "Assembly"
    sub.Label = "%s^%s" % (name, doc.Label)
    ac.joint_group(sub)
    try:
        if sub.ViewObject is not None:
            sub.ViewObject.Visibility = False
    except Exception as _fw_err:
        _fw_log("asmcomp.py:360", _fw_err)
    return sub


def mark_virtual(asm, link):
    """The subassembly component of a virtual assembly: [Assem1^Top]<1>, marked virtual."""
    from . import asminsert
    if not hasattr(link, asminsert.VIRTUAL_PROP):
        link.addProperty("App::PropertyBool", asminsert.VIRTUAL_PROP, "FreeCAD", "Virtual component (kept in the assembly)")
        link.setEditorMode(asminsert.VIRTUAL_PROP, 2)
    setattr(link, asminsert.VIRTUAL_PROP, True)
    link.Label = asminsert._instance(asm, "[%s]" % link.LinkedObject.Label, link)
    return link


def plain_label(label):
    """Pin<1> for FreeCAD's Pin<1>004 (a label taken twice in one document)."""
    import re
    return re.sub(r"(<\d+>)\d{3}$", r"\1", label)


def is_virtual_sub(comp):
    """A subassembly kept inside its assembly's document (virtual)."""
    target = getattr(comp, "LinkedObject", None)
    return ac.is_subassembly(comp) and target is not None and target.Document is comp.Document


def remove_virtual_source(sub, kids=()):
    """A virtual subassembly's own assembly, with its mates and components (this document only), unless a component
    still shows it. The virtual subassemblies in it go as well, by the same rule.
    kids: the subassembly component's own copies, gone first (they link these components)."""
    doc = sub.Document
    if any(ac.is_subassembly(o) and o not in kids for o in sub.InList):
        return
    jg = ac.joint_group(sub) if hasattr(sub, "Group") else None
    joints = [o for o in (getattr(jg, "Group", []) or [])] if jg is not None else []
    comps = [o for o in getattr(sub, "Group", []) or [] if o is not jg]
    inner = [c for c in comps if ac.is_subassembly(c)]
    virtual = [c.LinkedObject for c in inner if is_virtual_sub(c)]
    from . import asmreorg
    for c in inner:
        asmreorg.take_away(c)
    comps = [c for c in comps if c not in inner]
    order = [k for k in kids] + joints + comps + ([jg] if jg is not None else []) + [sub]
    for o in order:
        try:
            if o is not None and doc.getObject(o.Name) is not None:
                doc.removeObject(o.Name)
        except Exception as error:
            App.Console.PrintLog("FreeCAD: virtual subassembly: %s\n" % error)
    for v in virtual:
        remove_virtual_source(v)


def _free_name(folder, name, taken=""):
    """The file name.FCStd in folder, with a number when there is one already. (A name in the tree may have signs in it that
    a file can't have.)"""
    name = "".join("_" if ch in '<>:"/\\|?*' or ch < " " else ch for ch in name).strip(" .") or "Assem"
    n, path = 1, os.path.join(folder, name + ".FCStd")
    while os.path.exists(path) or os.path.normcase(path) == os.path.normcase(taken):
        n += 1
        path = os.path.join(folder, "%s_%d.FCStd" % (name, n))
    return path


def save_sub_external(asm, comp, path=None):
    """Save Assembly (in External File) on a virtual subassembly: it becomes Assem1.FCStd beside
    the assembly (asked where when not given), its components and mates kept."""
    from . import asmmenubar
    if not is_virtual_sub(comp):
        return None
    name = comp.LinkedObject.Label.split("^")[0]
    if path is None:
        folder = os.path.dirname(asm.Document.FileName or "") or App.getUserAppDataDir()
        from PySide import QtWidgets
        path, _ = QtWidgets.QFileDialog.getSaveFileName(Gui.getMainWindow(), "Save As",
                                                        os.path.join(folder, name + ".FCStd"), "FreeCAD (*.FCStd)")
        if not path:
            return None
    from . import savefirst
    if not savefirst.free(path):
        return None
    # it goes, and another component comes for the file: how this one stands in the assembly goes over to that
    from . import asmmenu, asmreorg
    looks, flexible, off, shown = asmreorg.display_of([comp]), ac.is_flexible(comp), is_suppressed(comp), asmmenu.shown(comp)
    if off:
        suppress(comp, False)
    if not shown and comp.ViewObject is not None:
        comp.ViewObject.Visibility = True       # else its components are hidden in the file
    comps, files = asmmenubar.dissolve(asm, comp), []
    for i, c in enumerate(comps):
        if is_virtual_sub(c):       # one inside it can't stay in this file: it stayed behind in the assembly
            files.append(_free_name(os.path.dirname(path), c.LinkedObject.Label.split("^")[0], path))
            comps[i] = save_sub_external(asm, c, files[-1])
    link = form_new_subassembly(asm, comps, path=path, virtual=False)
    if files:
        App.Console.PrintWarning("FreeCAD: Save Assembly (in External File): the virtual subassemblies inside it have files of "
                                 "their own now: %s.\n" % ", ".join(os.path.basename(f) for f in files))
    if flexible:
        ac.set_flexible(asm, link)
    asmreorg.give_display(link, looks)
    if off:
        suppress(link, True)
    elif not shown:
        link.ViewObject.Visibility = False
    return link


def browse_folder(doc):
    """Where Browse and the folder boxes of an assembly's pages start: beside the assembly. Before its first Save it is
    kept in a folder of FreeWorks' own (".../Unsaved/Drawing-x"), no place to look for a part or to save one: then, as
    Open does, in the folder last used."""
    from . import drawings, saveas
    folder = "" if drawings.temp_path(doc) else os.path.dirname(doc.FileName or "")
    return folder or saveas.last_folder()


def form_new_subassembly(asm, comps, path=None, virtual=None, origin=None):
    """The picked components move into a new subassembly, inserted here in their place; the
    mates among them go with them. As SolidWorks, it is virtual ([Assem1^Top], kept in this
    document); with a path (Save Assembly in External File) it is the file Assem1.FCStd.
    origin (asmpkg378, SW read 1127b): the subassembly's origin in this assembly's frame (None: this
    assembly's own origin, "Reuse the parent assembly origin"); the components keep where they are.
    Returns the subassembly component."""
    from . import asmcpattern, asmremake, asmreorg
    if virtual is None:
        virtual = path is None
    comps = [c for c in comps if c is not None]
    if not virtual:
        comps = asmreorg.can_go(comps, None, "Form New Subassembly")
    if not comps:
        return None
    origin = App.Placement(origin) if origin is not None else App.Placement()
    inside = {c: origin.inverse().multiply(c.Placement) for c in comps}     # each where it is, in the new frame
    top_doc = asm.Document
    if virtual:
        new_doc = top_doc
        sub = virtual_assembly(top_doc)
    else:
        folder = os.path.dirname(top_doc.FileName or "") or App.getUserAppDataDir()
        name = _next_assembly_name(folder)
        path = path or os.path.join(folder, name + ".FCStd")
        try:
            new_doc = App.newDocument(name, name, True, False)    # no window of its own, as SolidWorks
        except TypeError:
            new_doc = App.newDocument(name)
        sub = ac.make_assembly(new_doc)
        new_doc.saveAs(path)
        new_doc.Label = os.path.splitext(os.path.basename(path))[0]
        sub.Label = new_doc.Label
    fixed = ac.grounded(asm)
    copies = {}
    configs = {}
    taken = {}
    for c in comps:
        if ac.is_subassembly(c):
            copies[c] = asmreorg.put(sub, c, inside[c])
            continue
        target, config = asmreorg._part_of(c)     # an instance in its own configuration: the part itself
        link = sub.newObject("App::Link", "Component")
        link.LinkedObject = asmreorg.bring(sub, c, target, taken)
        link.Label = c.Label
        asmreorg.still_virtual(sub, link, c, taken)
        link.Placement = inside[c]
        copies[c] = link
        configs[link] = config
    sub.Document.recompute()
    for link, config in configs.items():
        asmreorg._same_configuration(link, config)
    for c, link in copies.items():
        asmreorg.same_look(link, c)
    for c in [c for c in comps if c in fixed] or comps[:1]:     # what was fixed stays fixed; else, as SolidWorks, the
        if copies[c] not in ac.grounded(sub):                   # first component picked is
            ac.fix(sub, copies[c])
        if not ac.is_flexible(copies[c]):
            copies[c].Placement = inside[c]
    stay = ac._save_placements(sub)
    # the mates among the picked components go with them; those between one of them and the rest stay in the top
    # assembly, as SolidWorks keeps them: made again on the component inside the new subassembly
    names = {c.Name: link for c, link in copies.items()}
    among, across = asmremake.of(asm, names)
    kinds = {c.Name: asmremake.names(c) for c in comps}     # a pick inside a subassembly: by what its components are called
    lost = asmremake.make(sub, among, asmremake.onto(copies))
    ac.solve(sub)
    # SolidWorks leaves the components where they were: the solve can slide one along a mate that
    # lets it (a piston along its pin, which only the bore in the top assembly held)
    solved = ac._save_placements(sub)
    ac._restore_placements(sub, stay)
    if not all(ac.satisfied(j) for j in ac.mates(sub) if not getattr(j, "Suppressed", False)):
        ac._restore_placements(sub, solved)
    new_doc.recompute()
    if not virtual:
        new_doc.save()
    # out of the top assembly: their mates, their fixes, the components
    asmremake.delete(among + across)
    for j in list(ac.mates(asm)):       # one that could not be read
        owners = [r[0] for r in (getattr(j, "Reference1", None), getattr(j, "Reference2", None)) if r]
        if any(o in copies for o in owners):
            top_doc.removeObject(j.Name)
    for c in comps:
        if c in fixed:
            top_doc.removeObject(fixed[c].Name)
    was_fixed = any(c in fixed for c in comps)
    for c in comps:
        asmcpattern.deleted(asm, c)     # a pattern's copy: the pattern doesn't make it once more when it is edited
        asmreorg.take_away(c)
    link = ac.insert(asm, sub, origin)
    link.Placement = origin
    if virtual:
        mark_virtual(asm, link)
    if was_fixed and link not in ac.grounded(asm):
        ac.fix(asm, link)
    top_doc.recompute()
    asmreorg.settle(link)
    ac.solve(asm)       # FreeCAD's solver forgets the removed components (a new joint's undoSolve reads them)
    # FreeCAD's subassembly link holds its own copies of the components (Component003 for the
    # subassembly's Component): a mate on the subassembly names the copy, as a pick in the view does
    kids = {its.Name: mine for mine, its in ac.pair(ac.sub_components(link), ac.components(sub))}
    asmreorg.hidden_too(link, list(copies.values()))

    def inside_it(p):
        if p[0] in names:
            kid = kids.get(names[p[0]].Name)
            return (link, "%s.%s" % (kid.Name, asmremake.along(kinds[p[0]], kid, p[1]))) if kid is not None else None
        comp = top_doc.getObject(p[0])
        return (comp, p[1]) if comp is not None else None
    lost += asmremake.make(asm, across, inside_it)
    asmremake.tell("Form New Subassembly", lost)
    ac.solve(asm)
    if not virtual:
        try:
            from . import asmpm
            asmpm.hold_with(top_doc, new_doc)       # a top assembly not saved yet: the subassembly moves with it
        except Exception as _fw_err:
            _fw_log("asmcomp.py:564", _fw_err)
    # the top assembly stays the active document (FreeCAD made the new one active)
    try:
        App.setActiveDocument(top_doc.Name)
        Gui.ActiveDocument = Gui.getDocument(top_doc.Name)
    except Exception as _fw_err:
        _fw_log("asmcomp.py:570", _fw_err)
    return link


# ----------------------------------------------------------------------------- Make Independent
def instances(asm, comp):
    from .asmcfginst import source
    target = source(comp)
    return [c for c in ac.components(asm) if source(c) is target]


def _copy_as_open(doc, path):
    """A copy of doc's file with the changes that are not saved yet: a copy of the file alone has the part as it was at
    its last save. doc stays as it is, and still asks to be saved."""
    from . import swsave
    if not swsave._modified(doc) or getattr(doc, "Partial", False):
        shutil.copyfile(doc.FileName, path)
        return
    from . import asmpackgo, filecmds, saveas
    with saveas._NoEdit(), filecmds._without_session_locks(doc):
        saveas.save_copy(doc, path)
    asmpackgo.rebase_copy(doc, path)


def _same_kids(comp, old, new):
    """comp, a subassembly, is about to show new, a copy of its file old: this assembly's own components of it (their
    place in a flexible one, hidden or suppressed, their look, the mates on them) are to stay. FreeCAD throws away those
    that don't belong to the new file and makes others."""
    for kid in getattr(comp, "Group", None) or []:
        its = getattr(kid, "LinkedObject", None)
        if its is not None and its.Document is old:
            same = new.getObject(its.Name)
            if same is not None and same.TypeId == its.TypeId:
                kid.LinkedObject = same


def make_independent(asm, comp, path=None):
    """This instance gets its own copy of the part file (Plate_2.FCStd); the other instances keep
    the old one."""
    doc = part_document(comp)
    if doc is None or not doc.FileName:
        _tell("Make Independent", "Save the part first.")
        return None
    stem, ext = os.path.splitext(doc.FileName)
    if path is None:
        n = 2
        while os.path.exists("%s_%d%s" % (stem, n, ext)):
            n += 1
        path = "%s_%d%s" % (stem, n, ext)
    _copy_as_open(doc, path)
    new_doc = App.openDocument(path)
    from . import asmcfginst
    part, config = asmcfginst.source(comp), asmcfginst.configuration(comp)
    target_name = part.Name
    new_target = new_doc.getObject(target_name) or ac.part_object(new_doc)
    old_label = comp.Label
    _same_kids(comp, doc, new_doc)
    if getattr(comp, "LinkCopyOnChangeSource", None) is not None and asmcfginst.is_copy(comp):
        asmcfginst.set_configuration(comp, asmcfginst.configuration_of_part(part))      # its copy of the old part goes
    comp.LinkedObject = new_target
    if getattr(comp, "LinkCopyOnChangeSource", None) is not None:
        comp.LinkCopyOnChangeSource = None      # the old part would come back with a configuration
    if config != asmcfginst.configuration(comp):        # it showed another configuration than the part does: it still does
        asmcfginst.set_configuration(comp, config)
    comp.Label = ac._instance(asm, new_doc.Label) if new_doc.Label != doc.Label else old_label
    asm.Document.recompute()
    ac.solve(asm)
    return new_doc


def _holder(comp):
    """The subassembly component in the top assembly that shows comp (one of its copies of its parts)."""
    for o in getattr(comp, "InList", []):
        if ac.is_subassembly(o) and comp in (getattr(o, "Group", None) or []):
            return o
    return None


def _next_copy(path):
    stem, ext = os.path.splitext(path)
    n = 2
    while os.path.exists("%s_%d%s" % (stem, n, ext)):
        n += 1
    return "%s_%d%s" % (stem, n, ext)


def _shown_members(holder, sub_asm):
    """{name of the subassembly's component: the top assembly's copy of it in holder}."""
    members = set(ac.components(sub_asm))
    return {g.LinkedObject.Name: g for g in (holder.Group or [])
            if getattr(g, "LinkedObject", None) in members}


def _holder_refs(asm, holder):
    """[(mate, property, index of the path in it, the copy's name in the path)] of the top
    assembly's mates on the parts inside holder."""
    out = []
    for m in ac.mates(asm):
        for prop in ("Reference1", "Reference2"):
            ref = getattr(m, prop, None)
            if not ref:
                continue
            for k, path in enumerate(ref[1]):
                parts = path.split(".")
                if ref[0] is holder and len(parts) > 1:
                    out.append((m, prop, k, 0))
                elif ref[0] is asm and len(parts) > 2 and parts[0] == holder.Name:
                    out.append((m, prop, k, 1))
    return out


def make_nested_independent(comp):
    """Make Independent on a part inside a subassembly, picked in the top assembly (SolidWorks
    makes the parent subassembly independent with it): this instance of the subassembly gets its
    own copy of the subassembly file (Sub_2.FCStd) in which the part has its own copy (Plate_2.FCStd).
    The subassembly's other instances, here and in other files, keep the old files; the top
    assembly's mates on the parts inside it follow the new copies. Returns the new subassembly
    document, or None. (asmpkg357; provisional until the SolidWorks read A3-3)"""
    from . import asmmenu
    got = asmmenu.inner_source(comp)
    holder = _holder(comp)
    asm = asmmenu.assembly_of(holder) if holder is not None else None
    if got is None or asm is None:
        return None
    sub_asm, src = got
    sub_doc = sub_asm.Document
    part_doc = part_document(src)
    if part_doc is None or not part_doc.FileName or not sub_doc.FileName:
        _tell("Make Independent", "Save the subassembly and its parts first.")
        return None
    part_path = _next_copy(part_doc.FileName)
    sub_path = _next_copy(sub_doc.FileName)
    _copy_as_open(part_doc, part_path)
    _copy_as_open(sub_doc, sub_path)
    new_part = App.openDocument(part_path, True)
    new_sub = App.openDocument(sub_path, True)
    new_asm = new_sub.getObject(sub_asm.Name)
    new_src = new_sub.getObject(src.Name)
    from . import asmcfginst, asmfeature
    part = asmcfginst.source(src)       # itself, not its copy in another configuration or with the subassembly's holes
    target = new_part.getObject(part.Name) if part is not None else None
    if new_asm is None or new_src is None:
        _tell("Make Independent", "The copy of the subassembly could not be read.")
        return None
    asmfeature.show_part(new_src, target or ac.part_object(new_part))
    if new_part.Label != part_doc.Label:
        new_src.Label = ac._instance(new_asm, new_part.Label)
    new_sub.recompute()
    new_sub.save()
    # the top assembly: holder shows the new subassembly; its mates on the parts inside follow
    before = _shown_members(holder, sub_asm)
    old_names = {g.Name: name for name, g in before.items()}
    refs = _holder_refs(asm, holder)
    places = {c.Name: App.Placement(c.Placement) for c in ac.components(asm)}
    inside = {name: App.Placement(g.Placement) for name, g in before.items()}
    _same_kids(holder, sub_doc, new_sub)
    holder.LinkedObject = new_asm
    holder.recompute()
    after = _shown_members(holder, new_asm)
    if ac.is_flexible(holder):      # a flexible subassembly's parts keep where the top assembly moved them
        for name, g in after.items():
            if name in inside:
                g.Placement = inside[name]
    for m, prop, k, at in refs:
        ref = getattr(m, prop)
        paths = list(ref[1])
        parts = paths[k].split(".")
        name = old_names.get(parts[at])
        if name in after:
            parts[at] = after[name].Name
            paths[k] = ".".join(parts)
            setattr(m, prop, (ref[0], paths))
    for c in ac.components(asm):
        if c.Name in places:
            c.Placement = places[c.Name]
    if new_sub.Label != sub_doc.Label:
        holder.Label = ac._instance(asm, new_sub.Label)
    asm.Document.recompute()
    ac.solve(asm)
    _refresh()
    return new_sub


# ----------------------------------------------------------------------------- Component Display
_display_nodes = {}


def _style_node(comp, lines):
    """Wireframe: a draw style node at the top of the component's picture (a link's own
    DisplayMode only offers Link / ChildView)."""
    from pivy import coin
    vo = comp.ViewObject
    root = vo.RootNode
    old = _display_nodes.pop((comp.Document.Name, comp.Name), None)
    if old is not None:
        i = root.findChild(old)
        if i >= 0:
            root.removeChild(i)
    if lines:
        node = coin.SoDrawStyle()
        node.style = coin.SoDrawStyle.LINES
        node.setOverride(True)
        root.insertChild(node, 0)
        _display_nodes[(comp.Document.Name, comp.Name)] = node


def component_display(comp, name):
    """Component Display > Wireframe / Hidden Lines Visible / Hidden Lines Removed / Shaded With
    Edges / Shaded / Default Display."""
    vo = comp.ViewObject
    if vo is None:
        return False
    if not hasattr(comp, DISPLAY_PROP):
        comp.addProperty("App::PropertyString", DISPLAY_PROP, "FreeCAD", "Component Display")
        comp.setEditorMode(DISPLAY_PROP, 2)
    name = "" if name == "Default Display" else name
    try:
        _style_node(comp, name in ("Wireframe", "Hidden Lines Visible", "Hidden Lines Removed"))
    except Exception as error:
        App.Console.PrintLog("FreeCAD: component display: %s\n" % error)
    setattr(comp, DISPLAY_PROP, name)
    return True


def reapply_displays(asm):
    """After a file opens: each component's Component Display again."""
    for c in ac.components(asm):
        name = getattr(c, DISPLAY_PROP, "")
        if name and (c.Document.Name, c.Name) not in _display_nodes:
            component_display(c, name)


def is_wireframe(comp):
    return (comp.Document.Name, comp.Name) in _display_nodes


def display_of(comp):
    return getattr(comp, DISPLAY_PROP, "") or "Default Display"


# ----------------------------------------------------------------------------- Lightweight
def is_lightweight(comp):
    return bool(getattr(comp, LIGHT_PROP, False))


def set_lightweight(comp, on=True):
    """Set to Lightweight / Set to Resolved. FreeCAD always loads the whole part, so lightweight
    only marks the component and leaves it out of the
    assembly's recompute until it is resolved again."""
    if not hasattr(comp, LIGHT_PROP):
        comp.addProperty("App::PropertyBool", LIGHT_PROP, "FreeCAD", "Lightweight component")
        comp.setEditorMode(LIGHT_PROP, 2)
    setattr(comp, LIGHT_PROP, bool(on))
    try:
        comp.purgeTouched()
    except Exception as _fw_err:
        _fw_log("asmcomp.py:681", _fw_err)
    return True


# ----------------------------------------------------------------------------- Reload
def _component_state(doc):
    """A rebuild can clear Touched while the GUI still has unsaved changes."""
    from . import filecmds
    state = filecmds._reload_plan(doc)
    if state.modified:
        raise RuntimeError("%s has unsaved changes. Keep those edits before reloading." % doc.Label)
    return state


def _component_current(owner, comp, name):
    from . import scratchdoc
    if not scratchdoc.is_open(owner) or owner.getObject(name) is not comp:
        raise RuntimeError("The assembly or component changed. Select the component again.")


def load_full_component(comp, doc):
    """Resolve a partial part through the host and check the live link, not a reused name."""
    from . import filecmds, scratchdoc
    owner, name = comp.Document, comp.Name
    _component_current(owner, comp, name)
    if owner is doc or part_document(comp) is not doc:
        raise RuntimeError("The selected component no longer points to this file.")
    state = _component_state(doc)
    before = tuple(App.listDocuments().values())
    read_only = filecmds.is_read_only(doc)
    _component_current(owner, comp, name)
    if part_document(comp) is not doc or filecmds._reload_state(doc) != state:
        raise RuntimeError("The document changed before loading. Review the component first.")
    result = Gui.reload(state.name)
    _component_current(owner, comp, name)
    loaded = part_document(comp)
    if (result is False or not scratchdoc.is_open(loaded)
            or (loaded is not doc and any(loaded is other for other in before))
            or getattr(loaded, "Partial", False) or not loaded.FileName
            or not os.path.samefile(loaded.FileName, state.path)):
        raise RuntimeError("The full component could not be loaded. Check the linked file.")
    if read_only and not filecmds.is_read_only(loaded):
        filecmds.set_read_only(loaded, True)
    return loaded


def _restore_reload_context(previous, loaded):
    """Opening the linked file can make it active instead of the assembly."""
    if previous is None or loaded is None or previous is loaded:
        return
    from . import scratchdoc
    try:
        # Leave an intervening switch alone. Never activate a replacement
        # document with the same name as the original assembly.
        if App.ActiveDocument is not loaded or not scratchdoc.is_open(previous):
            return
        name = previous.Name
        App.setActiveDocument(name)
        if App.GuiUp and App.ActiveDocument is previous and scratchdoc.is_open(previous):
            Gui.setActiveDocument(name)
    except Exception as error:
        _fw_log("asmcomp.py:restore reload document", error)


def reload(comp):
    """Reload a clean part without silently discarding edits or rebinding replacement links."""
    from . import filecmds, scratchdoc
    previous, loaded = App.ActiveDocument, None
    try:
        doc = part_document(comp)
        if doc is None or not doc.FileName:
            return False
        owner, component_name = comp.Document, comp.Name
        _component_current(owner, comp, component_name)
        if any("Touched" in o.State for o in doc.Objects):
            raise RuntimeError("%s has changes that are not saved. Save it first." % doc.Label)
        if getattr(doc, "Partial", False):
            loaded = load_full_component(comp, doc)
            return True

        state = _component_state(doc)
        read_only = filecmds.is_read_only(doc)
        links = []
        for link in owner.Objects:
            target = getattr(link, "LinkedObject", None)
            if getattr(target, "Document", None) is doc:
                links.append((link.Name, link, target.Name))
        _component_current(owner, comp, component_name)
        if part_document(comp) is not doc:
            raise RuntimeError("The selected component changed before reloading.")
        loaded = filecmds._reload_checked(doc, state)
        if read_only and not filecmds.is_read_only(loaded):
            filecmds.set_read_only(loaded, True)
        _component_current(owner, comp, component_name)
        if getattr(loaded, "Partial", False):
            raise RuntimeError("The component was only partially loaded. Check its references.")

        def checked_target(row):
            name, link, target_name = row
            _component_current(owner, link, name)
            if not scratchdoc.is_open(loaded):
                raise RuntimeError("The reloaded document closed.")
            target = loaded.getObject(target_name)
            if target is None or (link.LinkedObject is not None and link.LinkedObject is not target):
                raise RuntimeError("A linked object changed or is missing. Review the assembly links.")
            return target

        for row in links:
            checked_target(row)
        for row in links:
            target = checked_target(row)
            link = row[1]
            if link.LinkedObject is None:
                link.LinkedObject = target
        _component_current(owner, comp, component_name)
        owner.recompute()
        _component_current(owner, comp, component_name)
        if part_document(comp) is not loaded:
            raise RuntimeError("The reloaded part is no longer linked to this component.")
        return True
    except Exception as error:
        _tell("Reload", str(error))
        return False
    finally:
        _restore_reload_context(previous, loaded)


# ----------------------------------------------------------------------------- Replace Components
def replace_component(asm, comp, target, all_instances=False):
    """Replace Components: the component (or every instance of its part) now shows target; its
    mates keep their references by name (a face that is gone shows the mate's error)."""
    comps = instances(asm, comp) if all_instances else [comp]
    for c in comps:
        c.LinkedObject = target
        base, _, inst = c.Label.rpartition("<")
        c.Label = "%s<%s" % (ac.part_name(c), inst) if base else ac.part_name(c)
    asm.Document.recompute()
    ok = ac.solve(asm)
    return comps, ok


def replace_dialog(comp):
    """SolidWorks' Replace Components PropertyManager (it was a file dialog)."""
    from . import asmreplacecomp
    return asmreplacecomp.start(comp)
