# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Insert Component options, in Python.

- Make virtual: the component is kept inside the assembly file (a copy of the part in the
  assembly document), named "[Part^Assembly]<1>" as SolidWorks names a virtual component.
- Envelope: the component is a reference only: shown see-through blue, left out of the bill
  of materials and of mass properties.
- Thumbnail Preview: the picked file's thumbnail (FreeCAD saves one in the .FCStd).
- Show Rotate context toolbar: X / Y / Z buttons and an angle next to the pointer while the
  component follows it; each click turns it.
"""
import os
import zipfile

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtGui, QtWidgets

from . import asmcore as ac
from . import linkmat     # FreeCAD 26.3: a link's ShapeMaterial is ShapeAppearance

VIRTUAL_PROP = "FwVirtual"
ENVELOPE_PROP = "FwEnvelope"
ENVELOPE_BLUE = (0.45, 0.65, 1.0)


# ----------------------------------------------------------------------------- Make virtual
def make_virtual(asm, link):
    """The component's part copied into the assembly document and linked there instead. Returns the component: a
    subassembly is a new one."""
    from . import asmcfginst, asmfeature
    target = asmcfginst.source(link)        # with an assembly hole through it, or in another configuration, it shows one of this file
    own = asmcfginst.configuration(link) if asmcfginst.is_copy(link) else None
    doc = asm.Document
    if target is None or target.Document is doc:
        return link
    copies = doc.copyObject(target, True)
    copy = copies[0] if isinstance(copies, (list, tuple)) else copies
    if copy.ViewObject is not None:
        copy.ViewObject.Visibility = False
    from . import asmoptions, material
    if not ac.is_subassembly(link):
        material.carry(target, copy)
    prefix = asmoptions.virtual_prefix().strip()    # Options > Assemblies, Prefix for virtual components
    part = ("%s %s" % (prefix, ac.part_name(link))) if prefix else ac.part_name(link)
    copy.Label = "%s^%s" % (part, asm.Document.Label)
    if own:
        for sheet in [o for o in copy.OutListRecursive if o.TypeId == "Spreadsheet::Sheet"]:
            if "Configuration" in sheet.PropertiesList and own in sheet.getEnumerationsOfProperty("Configuration"):
                sheet.Configuration = own       # the part is this component's alone: it shows that configuration itself
    if ac.is_subassembly(link):
        _as_configured(target, copy, asmcfginst.configuration(link))
        moved = _moved_in_it(link, target, copy) if ac.is_flexible(link) else None
        link = _after_its_source(asm, link, copy)
        if moved is not None:
            ac.set_flexible(asm, link)      # (it was made anew, and rigid)
            _move_in_it(link, copy, moved)
    else:
        asmfeature.show_part(link, copy)
    if not hasattr(link, VIRTUAL_PROP):
        link.addProperty("App::PropertyBool", VIRTUAL_PROP, "FreeCAD", "Virtual component (kept in the assembly)")
        link.setEditorMode(VIRTUAL_PROP, 2)
    setattr(link, VIRTUAL_PROP, True)
    link.Label = _instance(asm, "[%s^%s]" % (part, asm.Document.Label), link)
    asmfeature.part_moved(asm, [link])
    doc.recompute()
    return link


def _moved_in_it(comp, source, copy):
    """{name of a component in copy: where the flexible subassembly comp has it}. source and copy are the assembly in its
    file and its virtual copy."""
    new = {its.Name: mine.Name for its, mine in zip(ac.components(source), ac.components(copy))}
    return {new[its.Name]: App.Placement(mine.Placement) for mine, its in ac.pair(ac.sub_components(comp), ac.components(source))
            if its.Name in new}


def _move_in_it(comp, source, places):
    for mine, its in ac.pair(ac.sub_components(comp), ac.components(source)):
        if its.Name in places:
            mine.Placement = places[its.Name]


def _after_its_source(asm, comp, source):
    """The subassembly comp made anew, showing source, an assembly in the same file. FreeCAD opens the objects of a file
    in the order they were made in: a component older than its source finds that one empty, throws its own components away
    and makes others, all of them hidden, without their colours and places, and the mates on them lose their faces."""
    from . import asmremake, asmreplacekind
    names = asmremake.names(comp)
    new = asmreplacekind.instead(asm, comp, source)
    for joint in ac.mates(asm):
        for prop in ("Reference1", "Reference2"):
            ref = getattr(joint, prop, None)
            if ref and ref[0] is new:
                setattr(joint, prop, (new, [asmremake.along(names, new, element) for element in ref[1]]))
    return new


def _as_configured(source, copy, name):
    """copy, a virtual copy of the assembly source, has no configurations of its own: its components are suppressed and
    hidden as in the configuration name of source, the one that was chosen, not as in the one its file shows now."""
    from . import asmcfginst, asmcomp, configs
    pairs = list(zip(ac.components(source), ac.components(copy)))
    mates = {its.Name: mine.Name for its, mine in zip(ac.mates(source), ac.mates(copy))}
    for its, mine in pairs:         # the mates that went with a component have other names here
        gone = getattr(its, asmcomp.SUPPRESSED_MATES_PROP, None)
        if gone:
            setattr(mine, asmcomp.SUPPRESSED_MATES_PROP, [mates[n] for n in gone if n in mates])
    table = asmcfginst._table(source.Document)
    if table is None or name not in table.names() or name == table.active():
        return
    for its, mine in pairs:
        off, hidden = (_ticked(table, configs.alias_of(its, kind, t=table), name) for kind in (configs.COMP, "Hide_"))
        if off is not None:
            asmcomp.suppress(mine, off, solve=False)
        if hidden is not None and not asmcomp.is_suppressed(mine):
            mine.ViewObject.Visibility = not hidden


def _ticked(table, alias, name):
    """What the row alias says in the configuration name, or None: the table has no such row."""
    from . import configs
    try:
        value = configs.cell_value(table, alias, name)
    except Exception:
        return None
    return None if value is None else value.strip() in ("1", "1.0")


def shown_again(doc):
    """Files saved before that (_after_its_source): the components of a virtual subassembly, all of them hidden by
    FreeCAD on opening, are shown as its source has them."""
    from . import asmcomp, cleanopen
    for comp in doc.Objects:
        if comp.TypeId != "Assembly::AssemblyLink" or not getattr(comp, VIRTUAL_PROP, False):
            continue
        source = comp.LinkedObject
        if source is None or source.Document is not doc or comp.ID > source.ID:
            continue
        kids = ac.pair(ac.sub_components(comp), ac.components(source))
        parts = [mine for mine, _its in kids if not ac.is_subassembly(mine)]     # a subassembly inside stayed shown
        if not parts or any(mine.ViewObject.Visibility or getattr(mine, asmcomp.INSIDE_PROP, False) for mine in parts):
            continue
        with cleanopen.unchanged(doc):
            for mine, its in kids:
                mine.ViewObject.Visibility = its.ViewObject.Visibility


def _instance(asm, name, link):
    taken = {c.Label for c in ac.components(asm) if c is not link}
    n = 1
    while "%s<%d>" % (name, n) in taken:
        n += 1
    return "%s<%d>" % (name, n)


def is_virtual(comp):
    return bool(getattr(comp, VIRTUAL_PROP, False))


# ----------------------------------------------------------------------------- Envelope
def make_envelope(link, on=True):
    if not hasattr(link, ENVELOPE_PROP):
        link.addProperty("App::PropertyBool", ENVELOPE_PROP, "FreeCAD", "Envelope (reference only)")
        link.setEditorMode(ENVELOPE_PROP, 2)
    setattr(link, ENVELOPE_PROP, bool(on))
    vo = getattr(link, "ViewObject", None)
    if vo is not None and hasattr(vo, "OverrideMaterial"):
        try:
            if on:
                m = App.Material()
                m.DiffuseColor = ENVELOPE_BLUE
                m.Transparency = 0.7
                linkmat.put(vo, m)
                vo.OverrideMaterial = True
            else:
                vo.OverrideMaterial = False
        except Exception as error:
            App.Console.PrintLog("FreeCAD: envelope look: %s\n" % error)
    return link


def is_envelope(comp):
    return bool(getattr(comp, ENVELOPE_PROP, False))


EXCLUDE_PROP = "FwExcludeBOM"


def is_excluded(comp):
    return bool(getattr(comp, EXCLUDE_PROP, False))


def set_excluded(comp, on=True):
    """Component Properties > Exclude from bill of materials."""
    if not hasattr(comp, EXCLUDE_PROP):
        comp.addProperty("App::PropertyBool", EXCLUDE_PROP, "FreeCAD", "Left out of the bill of materials")
        comp.setEditorMode(EXCLUDE_PROP, 2)
    setattr(comp, EXCLUDE_PROP, bool(on))


def _out_of_bom(comp):
    return is_envelope(comp) or is_excluded(comp)


def envelope_labels(doc):
    out = set()
    for obj in doc.Objects:
        if is_envelope(obj):
            out.add(obj.Label)
            out.add(ac.part_name(obj))
    return out


def _file(comp):
    try:
        from . import asmfeature
        return asmfeature.linked(comp).Document.FileName or ""
    except Exception:
        return ""


def filter_bom(bom):
    """A bill of materials without the envelope components' rows (SolidWorks leaves envelopes
    out). A row is matched by its file; a part also used as a normal component keeps its row."""
    doc = bom.Document
    asm = ac.assembly_of(doc)
    if asm is None:
        return False
    comps = ac.components(asm)
    env = [c for c in comps if _out_of_bom(c)]
    if not env:
        return False
    keep = {_file(c) for c in comps if not _out_of_bom(c)}
    files = {_file(c) for c in env} - keep - {""}
    labels = {c.Label for c in env}
    removed = False
    try:
        cols = _columns(bom)
        rows = _rows(bom)
        for r in reversed(range(2, rows + 1)):
            values = [str(_cell(bom, "%s%d" % (c, r))).lstrip("'") for c in cols]
            if any(v in files or v in labels for v in values):
                bom.removeRows(str(r), 1)
                removed = True
    except Exception as error:
        App.Console.PrintLog("FreeCAD: envelope BOM: %s\n" % error)
    return removed


def _cell(sheet, addr):
    try:
        return sheet.getContents(addr) or ""
    except Exception:
        return ""


def _columns(sheet):
    out = []
    for i in range(26):
        c = chr(ord("A") + i)
        if not _cell(sheet, "%s1" % c):
            break
        out.append(c)
    return out


def _rows(sheet):
    n = 1
    while _cell(sheet, "A%d" % (n + 1)) or _cell(sheet, "B%d" % (n + 1)):
        n += 1
    return n


class _BomObserver:
    def slotRecomputedObject(self, obj):
        if obj.TypeId == "Assembly::BomObject" and not getattr(self, "busy", False):
            self.busy = True
            try:
                filter_bom(obj)
            finally:
                self.busy = False


_observer = None


def install_bom_filter():
    global _observer
    if _observer is None:
        _observer = _BomObserver()
        App.addDocumentObserver(_observer)


def patch_massprops():
    """Mass properties of an assembly: its components without the envelopes."""
    try:
        from . import massprops
    except Exception:
        return
    if getattr(massprops, "_fw_envelope", False):
        return
    old = massprops._targets

    def _targets():
        objs, label = old()
        asm = ac.assembly_of(App.ActiveDocument) if label != "Selected items" else None
        if asm is not None:         # its components are counted below, also when none of them is shown
            objs = [o for o in objs if not _of(asm, o)] + [asm]
        out = []
        for obj in objs:
            if obj.TypeId == "Assembly::AssemblyObject":
                from .asmevaluate import _suppressed
                out += [c for c in ac.components(obj) if not is_envelope(c) and not _suppressed(c) and
                        (massprops._solids_of(c) or massprops.INCLUDE_HIDDEN) and (massprops.INCLUDE_HIDDEN or _shown(c))]
            elif not is_envelope(obj):
                out.append(obj)
        return out, label

    def _of(asm, obj):
        """obj is the assembly, a component of it or in one of its subassemblies."""
        while obj is not None and obj is not asm:
            obj = next((o for o in obj.InList if o.TypeId in ("Assembly::AssemblyObject", "Assembly::AssemblyLink")
                        and obj in o.Group), None)
        return obj is asm

    def _shown(c):
        vo = getattr(c, "ViewObject", None)
        return vo is None or vo.Visibility

    massprops._targets = _targets
    bm0 = massprops.body_material

    def body_material(obj):
        """A component of an assembly weighs with its part's own material, and with the mass its
        part overrides (SolidWorks' assembly Mass Properties add up the parts as they are)."""
        got = bm0(obj)
        if got[1] or obj is None or obj.TypeId not in ("App::Link", "Assembly::AssemblyLink"):
            return got
        try:
            from . import asmevaluate as ae
            over = ae.part_mass_override(obj)
            if over:
                vol = sum(s.Volume for s in massprops._solids_of(obj))
                if vol > 0:
                    return "(override)", over / (vol * 1e-6)
            from . import asmfeature
            part = asmfeature.linked(obj)
            if getattr(part, "Document", None) is not None:
                from . import material
                own = bm0(part)         # (the component shows a cut copy of it: that one has none)
                if own[1]:
                    return own
                d = material.density_of(part) or ae._density(obj, 0.0)
                if d:
                    return material.of(part)[1] or "(part material)", d
        except Exception as error:
            App.Console.PrintLog("FreeCAD: component material: %s\n" % error)
        return got
    massprops.body_material = body_material
    massprops._fw_envelope = True


# ----------------------------------------------------------------------------- Thumbnail Preview
def thumbnail(doc, size=96):
    """The picture FreeCAD saved in the file (thumbnails/Thumbnail.png), else None."""
    path = getattr(doc, "FileName", "") or ""
    if not path or not os.path.isfile(path):
        return None
    try:
        with zipfile.ZipFile(path) as z:
            data = z.read("thumbnails/Thumbnail.png")
    except Exception:
        return None
    pm = QtGui.QPixmap()
    if not pm.loadFromData(data):
        return None
    return pm.scaled(size, size, QtCore.Qt.KeepAspectRatio, QtCore.Qt.SmoothTransformation)


# ----------------------------------------------------------------------------- Rotate context toolbar
NEAR = 48           # pixels: the pointer this close to the bar may be on its way to it


class RotateBar(QtWidgets.QFrame):
    """X, Y, Z and the angle: each click turns the component that follows the pointer."""

    def __init__(self, panel):
        super().__init__(Gui.getMainWindow(), QtCore.Qt.Tool | QtCore.Qt.FramelessWindowHint)
        self.setObjectName("FW_InsertRotateBar")
        self.panel = panel
        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(2)
        self.buttons = {}
        for axis in ("X", "Y", "Z"):
            b = QtWidgets.QToolButton()
            b.setObjectName("FW_InsertRotate%s" % axis)
            b.setText(axis)
            b.setToolTip("Rotate about %s" % axis)
            b.clicked.connect(lambda _=False, a=axis: panel.rotate(a))
            lay.addWidget(b)
            self.buttons[axis] = b
        self.angle = QtWidgets.QDoubleSpinBox()
        self.angle.setObjectName("FW_InsertRotateAngle")
        self.angle.setRange(-360.0, 360.0)
        self.angle.setDecimals(2)
        self.angle.setSuffix("deg")
        self.angle.setValue(90.0)
        lay.addWidget(self.angle)

    def follow(self):
        """Goes along beside the pointer, and waits when the pointer comes to it. (It always moved on: nobody could click it.)"""
        at = QtGui.QCursor.pos()
        if not self.isVisible() or not self.frameGeometry().adjusted(-NEAR, -NEAR, NEAR, NEAR).contains(at):
            self.move(at + QtCore.QPoint(24, 24))

    def keyPressEvent(self, event):
        if event.key() == QtCore.Qt.Key_Escape:
            # the keyboard is in the angle here: Esc ends the command, as it does over the 3D view
            QtCore.QTimer.singleShot(0, self.panel.reject)
        else:
            super().keyPressEvent(event)

    def moveEvent(self, event):
        super().moveEvent(event)
        from . import asmpm
        asmpm.keep_on_screen(self, True)      # pkg300: it follows the pointer, whole on the screen
