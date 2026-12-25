# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks-style starting of part features.

FreeCAD disables every feature command while a task dialog is open, and a
sketch in edit is a task dialog. SolidWorks keeps the features live while you
sketch: clicking one closes the sketch first (sketchstart handles new blank sketches),
then starts the feature. Extrude, Cut, Revolve and the other sketch-based
features use the sketch that was open.

Sketch with nothing selected waits for a plane or flat face (sketchstart.py);
Hole Wizard from the model asks for a face and places points (holewizard.py);
a drawing tool (Line, Rectangle...) with no sketch open asks for a plane or face,
opens the sketch there and starts the tool.

Selecting the body itself and starting Fillet or Chamfer rounds every edge,
the same as selecting the body in the SolidWorks FeatureManager tree.

Options > Sketch > "Use fully defined sketches" (parameter UseFullyDefinedSketches, off by
default, as in SolidWorks): a sketch-based feature refuses an under-defined sketch and the sketch
stays as it was.
"""
from . import editobj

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
from PySide import QtCore, QtGui, QtWidgets

from . import advancedhole, directfeatures, holelegacy, holeoptions, holeslot, holewizard, material, moveface, naming, paths, patterns, previewstyle, refrepair, rib
from . import sketchstart, suppress, thread

# New features get SolidWorks names (Boss-Extrude1, Fillet1...). featureflow is
# loaded with the ribbon, so this starts with the SolidWorks look.
naming.install()
sketchstart.install()
previewstyle.install()
refrepair.install()
material.install()
rib.register()
suppress.register()
thread.register()
moveface.register()
directfeatures.register()
patterns.register()
advancedhole.register()
holeoptions.register()
holeslot.register()
holelegacy.register()
from . import liveplane
liveplane.register()

# Features that consume the sketch that was open when they were started.
SKETCH_FEATURES = {
    "PartDesign_Pad", "PartDesign_Pocket", "PartDesign_Revolution", "PartDesign_Groove",
    "PartDesign_AdditivePipe", "PartDesign_SubtractivePipe",
    "PartDesign_AdditiveLoft", "PartDesign_SubtractiveLoft",
    "PartDesign_AdditiveHelix", "PartDesign_SubtractiveHelix", "PartDesign_Hole",
    rib.COMMAND,
}
# Sketch features that "Use fully defined sketches" applies to (the Hole Wizard places its own points)
FULLY_DEFINED_PARAM = "UseFullyDefinedSketches"
NEEDS_DEFINED = SKETCH_FEATURES - {"PartDesign_Hole"}
# Features that work on the solid and start from the current selection or none.
SOLID_FEATURES = {
    "PartDesign_Fillet", "PartDesign_Chamfer", "PartDesign_Draft", "PartDesign_Thickness",
    "PartDesign_Mirrored", "PartDesign_LinearPattern", "PartDesign_PolarPattern",
    "PartDesign_MultiTransform", "PartDesign_Scaled", "PartDesign_Boolean",
    "PartDesign_Plane", "PartDesign_Line", "PartDesign_Point", "PartDesign_CoordinateSystem",
}
FEATURES = SKETCH_FEATURES | SOLID_FEATURES
ALL_EDGES = {"PartDesign_Fillet", "PartDesign_Chamfer"}
# Dress-ups that need faces picked inside the command; a whole body means "start empty".
FACE_DRESSUPS = {"PartDesign_Draft", "PartDesign_Thickness"}


# rcmenus pkg269: SolidWorks' Sketch button (Sketch toolbar, Insert > Sketch) stays live while a sketch is
# open and a click exits that sketch, the same as Exit Sketch; FreeCAD greys PartDesign_NewSketch there.
SKETCH_TOGGLE = ("PartDesign_NewSketch", "Sketcher_NewSketch")


def handles(native):
    return native in FEATURES or sketchstart.handles(native) or sketchstart.is_draw_tool(native)


def editing_sketch():
    try:
        gdoc = Gui.ActiveDocument
        edit = gdoc.getInEdit() if gdoc is not None else None
        if edit is not None and editobj.type_id(edit) == "Sketcher::SketchObject":
            return editobj.of(edit)
    except Exception as _fw_err:
        _fw_log("featureflow.py:96", _fw_err)
    return None


def enabled(native):
    """True when only an open sketch stops the native command from running,
    or for a drawing tool that will start its own sketch."""
    if native in SKETCH_TOGGLE and editing_sketch() is not None:
        return True             # rcmenus pkg269: Sketch while sketching = Exit Sketch (SolidWorks)
    if sketchstart.draw_enabled(native):
        return True
    if sketchstart.waiting() is not None and _takes_over(native):
        return True             # SolidWorks: another command replaces the waiting Edit Sketch PM
    if native not in FEATURES and editing_sketch() is not None and leaves_sketch(native):
        return True             # extapps78: an Insert feature closes the sketch and starts (SolidWorks)
    if native not in FEATURES or editing_sketch() is None:
        return False
    try:
        return bool(Gui.Command.get(native).isActive())
    except Exception:
        return False


def _is_empty(sketch):
    return not sketch.Geometry and not sketch.ExternalGeometry


def _leave_for_feature(sketch, select, native=None):
    """Only the sketch reset observer may retire a new, empty sketch."""
    try:
        from . import asmincontext
        doc, name = sketch.Document, sketch.Name
        gui = Gui.ActiveDocument

        def current():
            return (asmincontext.in_front(doc) and gui is Gui.ActiveDocument
                    and App.listDocuments().get(doc.Name) is doc and doc.getObject(name) is sketch)

        if not current() or editing_sketch() is not sketch:
            return False
        holewizard.forget(name, sketch)
        rib.forget_sketch(name)
        sketchstart.forget_resume(doc.Name, name)
        from . import quickrebuild      # speed-053u: the close is part of the feature's click (no event loop inside)
        with quickrebuild.quiet(native):
            Gui.runCommand("Sketcher_LeaveSketch", 0)
        if not current() or not asmincontext.at_rest():
            return False
        Gui.Selection.clearSelection()
        if not current() or not asmincontext.at_rest():
            return False
        if select:
            asmincontext.pick(sketch)
        return current() and asmincontext.at_rest()
    except Exception as error:
        _fw_log("featureflow.py:leave-owner", error)
        return False


def _body_to_tip(native):
    """A whole body selected for Fillet/Chamfer means every edge of its solid.

    For Shell and Draft the body selection is dropped so the command starts
    empty and the faces are picked in its panel, as in SolidWorks.
    """
    if native not in ALL_EDGES and native not in FACE_DRESSUPS:
        return
    try:
        selection = Gui.Selection.getSelectionEx()
    except Exception:
        return
    if len(selection) != 1 or selection[0].SubElementNames:
        return
    body = selection[0].Object
    if body.TypeId != "PartDesign::Body" or body.Tip is None:
        return
    Gui.Selection.clearSelection()
    if native in ALL_EDGES:
        Gui.Selection.addSelection(body.Tip)


AXIS_FEATURES = ("PartDesign_Revolution", "PartDesign_Groove")
ENTITY_PARAM = "SketchEntityPickUsesSketch"


def _sketch_from_entities(native):
    """GitHub #4: a sketch line (or point) picked in the window before Extrude/Revolve/... made FreeCAD use that
    one edge as the profile ("Could not revolve the sketch!", an invalid feature). SOLIDWORKS uses the whole sketch,
    and for Revolve / Revolved Cut a picked line is the Axis of Revolution. Faces keep FreeCAD's region profile.
    Mod/FreeWorks SketchEntityPickUsesSketch (default on)."""
    if native not in SKETCH_FEATURES or native == "PartDesign_Hole":
        return
    try:
        if not paths.params().GetBool(ENTITY_PARAM, True):
            return
        sel = Gui.Selection.getSelectionEx()
        if len(sel) != 1 or sel[0].Object.TypeId != "Sketcher::SketchObject":
            return
        subs = list(sel[0].SubElementNames)
        if not subs or any(not s.startswith(("Edge", "Vertex")) for s in subs):
            return
        sketch = sel[0].Object
        axis = None
        edges = [s for s in subs if s.startswith("Edge")]
        if native in AXIS_FEATURES and len(edges) == 1:
            try:
                curve = sketch.Shape.getElement(edges[0]).Curve
                if type(curve).__name__ in ("Line", "LineSegment"):
                    axis = edges[0]
            except Exception as err:
                _fw_log("featureflow.py:entity-axis", err)
        Gui.Selection.clearSelection()
        from . import asmincontext
        asmincontext.pick(sketch)
        if axis:
            QtCore.QTimer.singleShot(400, lambda: _axis_from_pick(sketch.Document.Name, sketch.Name, axis))
    except Exception as err:
        _fw_log("featureflow.py:entity-sketch", err)


def _axis_from_pick(doc_name, sketch_name, edge, tries=10):
    """Puts the new Revolve/Groove's axis on the picked sketch line the way a pick in its panel does (so the
    panel's OK keeps it): the axis list's "Select reference..." entry, then the line."""
    try:
        doc = App.getDocument(doc_name)
        sketch = doc.getObject(sketch_name)
        feats = [o for o in doc.Objects if o.TypeId in ("PartDesign::Revolution", "PartDesign::Groove")
                 and getattr(o, "Profile", None) and o.Profile[0] is sketch]
        if not feats:
            return
        feat = feats[-1]
        combo = None
        for cb in Gui.getMainWindow().findChildren(QtWidgets.QComboBox, "axis"):
            if cb.isVisible():
                combo = cb
        if combo is None:      # the FreeWorks Revolve panel hides FreeCAD's axis list behind its own Axis box
            for cb in Gui.getMainWindow().findChildren(QtWidgets.QComboBox, "axis"):
                if cb.window().isVisible() and cb.count() > 0:
                    combo = cb
        if combo is None or combo.count() < 1:
            if tries > 0:
                QtCore.QTimer.singleShot(100, lambda: _axis_from_pick(doc_name, sketch_name, edge, tries - 1))
            return
        last = combo.count() - 1
        combo.setCurrentIndex(last)
        try:
            combo.activated[int].emit(last)
        except Exception:
            combo.activated.emit(last)

        def pick():
            try:
                Gui.Selection.clearSelection()
                from . import asmincontext
                asmincontext.pick(sketch, edge)
                QtCore.QTimer.singleShot(150, check)
            except Exception as err:
                _fw_log("featureflow.py:axis-pick", err)

        def check():
            try:
                ref = feat.ReferenceAxis
                if not (ref and ref[0] is sketch and list(ref[1]) == [edge]):
                    feat.ReferenceAxis = (sketch, [edge])      # the panel did not take the pick: set it directly
                Gui.Selection.clearSelection()
                doc.recompute()
            except Exception as err:
                _fw_log("featureflow.py:axis-check", err)
        QtCore.QTimer.singleShot(100, pick)
    except Exception as err:
        _fw_log("featureflow.py:axis", err)


def _selected_sketches():
    try:
        return [s.Object for s in Gui.Selection.getSelectionEx()
                if s.Object.TypeId == "Sketcher::SketchObject"]
    except Exception:
        return []


def _under_defined(sketches):
    out = []
    for sketch in sketches:
        try:
            sketch.solve()
            if not sketch.FullyConstrained:
                out.append(sketch)
        except Exception as _fw_err:
            _fw_log("featureflow.py:173", _fw_err)
    return out


def refuses(native, sketches):
    """Use fully defined sketches: tell why and return True when a sketch is under defined."""
    if native not in NEEDS_DEFINED or not paths.params().GetBool(FULLY_DEFINED_PARAM, False):
        return False
    loose = _under_defined(sketches)
    if not loose:
        return False
    names = ", ".join(s.Label for s in loose)
    QtWidgets.QMessageBox.warning(
        Gui.getMainWindow(), "Sketch not fully defined",
        "%s is under defined. Features can only use fully defined sketches.\n\n"
        "Add dimensions or relations until the sketch is fully defined, or turn off "
        "Options > Sketch > Use fully defined sketches." % names)
    return True


def _takes_over(native):
    return native in FEATURES or sketchstart.handles(native) or sketchstart.is_draw_tool(native)


def _replace_picker(native):
    """A feature, Sketch or a drawing tool started while the plane/face picker still waits (nothing
    picked yet): SolidWorks closes that PropertyManager and starts the new command. True when done."""
    picker = sketchstart.waiting()
    if picker is None or not _takes_over(native):
        return False
    same = picker.feature == native or (sketchstart.handles(native) and picker.feature is None and
                                       picker.on_face is None and picker.tool is None)
    if same:
        return True             # that very command is already waiting for its plane
    doc, gui = App.ActiveDocument, Gui.ActiveDocument
    if not picker.reject():
        return True
    if doc is App.ActiveDocument and gui is Gui.ActiveDocument:
        _start_when_free(native, replace=True)
    return True


def run(native):
    """Start a feature SolidWorks-style. Returns True when it was handled here."""
    if native in SKETCH_TOGGLE and editing_sketch() is not None:
        Gui.runCommand("Sketcher_LeaveSketch", 0)       # rcmenus pkg269: the Sketch button toggles the sketch off
        return True
    if _replace_picker(native):
        return True
    if (native in SKETCH_FEATURES or sketchstart.handles(native) or sketchstart.is_draw_tool(native)) \
            and sketchstart.take_imported(native):
        return True             # several imported solids: the page asks which one
    if sketchstart.handles(native):
        return sketchstart.run(native)
    if native == "PartDesign_Pocket":
        from . import wecut     # a weldment: the cut goes through the members (commands pkg185)
        if wecut.run():
            return True
    if native == "PartDesign_Chamfer":
        from . import wechamfer     # a weldment: member edges (commands pkg186)
        if wechamfer.run():
            return True
    if sketchstart.is_draw_tool(native):
        return sketchstart.run_draw(native)
    if native not in FEATURES and editing_sketch() is not None and leaves_sketch(native):
        return _leave_sketch_then(native)       # extapps78
    if native not in FEATURES:
        return False
    sketch = editing_sketch()
    used = [sketch] if sketch is not None and not _is_empty(sketch) else _selected_sketches()
    try:        # Options > Sketch > Prompt to close sketch (fwsketch thread, fix57)
        from .fwsketch import sketchclose
        sketchclose.ask(native, used)
    except Exception as _fw_err:
        _fw_log("featureflow.py:248", _fw_err)
    if refuses(native, used):
        return True
    if sketch is None:
        _sketch_from_entities(native)
        if holewizard.handles(native) and holewizard.run(native):
            return True
        if sketchstart.run_feature(native):
            return True
        from . import sweeploftpm
        if sweeploftpm.run_first(native):
            return True
        _body_to_tip(native)
        from . import asmincontext, contours
        contours.quiet_start(native, used)
        asmincontext.begin()
        from . import editrescue
        editrescue.arm()
        return False
    empty = _is_empty(sketch)
    if not _leave_for_feature(sketch, not empty and native in SKETCH_FEATURES, native):
        return True
    # Let the closed sketch's task panel go before the feature opens its own.
    _start_when_free(native, profile=sketch if not empty and native in ("PartDesign_Pad", "PartDesign_Pocket") else None)
    return True


# --------------------------------------------------------------- extapps78: Insert features from a sketch
# SolidWorks keeps the Insert menu (and the Features tab) on while a sketch is open: a click closes the sketch
# and starts the feature. Our feature commands refuse while any task dialog is open, and the sketch is one.
_INSERT = {}
_NOT_FROM_SKETCH = {"Sketch", "Sketch3D", "Sketch3DOnPlane", "DerivedSketch", "cmd:SWStyle_SketchFromDrawing",
                    "cmd:SWStyle_ExplodeLineSketch"}
# features that take the closed sketch as their input: it stays picked, as for Extrude
_SKETCH_INPUT = {"SM_SketchedBend", "Wrap", "SketchDrivenPattern", "SplitLine", "ProjectedCurve", "WE_StructuralMember",
                 "CompositeCurve", "HelixSpiral"}


def _insert_natives():
    """{command: catalog key} of the part's Insert menu, without the sketch entries."""
    if "all" in _INSERT:
        return _INSERT["all"]
    found = {}
    try:
        from . import catalog, swmenus

        def walk(entries):
            for entry in entries:
                if entry == swmenus.S:
                    continue
                target = entry if isinstance(entry, str) else entry[1]
                if isinstance(target, (tuple, list)):
                    walk(target)
                    continue
                if target in _NOT_FROM_SKETCH or target.startswith("fn:") or target.startswith("when:"):
                    continue
                if target.startswith("cmd:"):
                    for name in target[4:].split("|"):
                        found.setdefault(name, target)
                elif target in catalog.BY_KEY:
                    for name in catalog.BY_KEY[target].natives:
                        found.setdefault(name, target)
        for entry in swmenus.INSERT[1]:
            if not isinstance(entry, str) and entry[0] == "when:part":
                walk(entry[1])
    except Exception as _fw_err:
        _fw_log("featureflow.py:insert", _fw_err)
    found = dict((n, k) for n, k in found.items() if not n.startswith("Sketcher_") and n not in FEATURES)
    _INSERT["all"] = found
    return found


class _NoDialog:
    """Gui.Control as a command sees it once the sketch is closed: no task dialog open."""

    def __init__(self, real):
        self._real = real

    def activeDialog(self):
        return False

    def __getattr__(self, name):
        return getattr(self._real, name)


def _active(native):
    try:
        c = Gui.Command.get(native)
        return c is not None and bool(c.isActive())
    except Exception:
        return False


def _active_without_sketch(native):
    """The command's own IsActive with the sketch's task dialog out of the way. Anything else it checks (a solid
    to act on, a picked face...) still counts, so a feature with nothing to act on stays greyed."""
    real = Gui.Control
    try:
        Gui.Control = _NoDialog(real)
        return _active(native)
    finally:
        Gui.Control = real


# these say that they can run, but their page does not come while a sketch is open
_ASSEMBLY_PAGES = {"SWStyle_CopyWithMates", "SWStyle_AssemblyBOM", "SWStyle_SmartFasteners"}


def _sketch_of_assembly(sketch):
    """True for a sketch that is in the assembly itself, not in one of its parts."""
    try:
        from . import asmcore
        asm = asmcore.assembly_of(sketch.Document)
        return asm is not None and sketch in asm.Group
    except Exception as error:
        _fw_log("featureflow.py:assembly-sketch", error)
        return False


def _assembly_native(native):
    """True for a command of the Assembly tab, while a sketch of the assembly is open."""
    sketch = editing_sketch()
    if sketch is None or not _sketch_of_assembly(sketch) or "cmd:" + native in _NOT_FROM_SKETCH:
        return False
    from . import asmui
    return any(native in button[2] for button in asmui.ASSEMBLY_BUTTONS)


def leaves_sketch(native):
    """True for a part Insert command, or one of the Assembly tab, that only the open sketch keeps from running."""
    if not native or not (native in _insert_natives() or _assembly_native(native)):
        return False
    try:
        dialog = Gui.Control.activeDialog()
    except Exception:
        dialog = False
    if not dialog or (_active(native) and native not in _ASSEMBLY_PAGES):
        return False
    return _active_without_sketch(native)


def _leave_sketch_then(native):
    """Closes the open sketch the way a featureflow feature does (Prompt to close sketch, an empty sketch left
    out), then starts native. True: handled here."""
    sketch = editing_sketch()
    if sketch is None:
        return False
    used = [sketch] if not _is_empty(sketch) else []
    try:
        from .fwsketch import sketchclose
        sketchclose.ask(native, used)
    except Exception as _fw_err:
        _fw_log("featureflow.py:leave-ask", _fw_err)
    select = not _is_empty(sketch) and _insert_natives().get(native) in _SKETCH_INPUT
    if _sketch_of_assembly(sketch):
        return _leave_assembly_sketch(native, sketch, select)
    if not _leave_for_feature(sketch, select, native):
        return True
    _start_when_free(native)
    return True


def _leave_assembly_sketch(native, sketch, select):
    """The same for a sketch of an assembly. The assembly is in edit again when its sketch is closed: _leave_for_feature
    and _start_when_free take that for an open page and start nothing."""
    global _launch_ticket
    doc, name = sketch.Document, sketch.Name
    Gui.runCommand("Sketcher_LeaveSketch", 0)
    if editing_sketch() is not None:
        return True             # it did not close: everything stays as it is
    Gui.Selection.clearSelection()
    if select:
        Gui.Selection.addSelection(doc.Name, name)
    ticket = _launch_ticket = object()

    def go(tries=80):
        if ticket is not _launch_ticket or App.ActiveDocument is not doc or editing_sketch() is not None:
            return
        if Gui.Control.activeDialog():
            if tries:
                QtCore.QTimer.singleShot(25, lambda: go(tries - 1))
            return
        Gui.runCommand(native, 0)
    QtCore.QTimer.singleShot(0, go)
    return True


def _resume_sketch(gdoc, sketch):
    """Reopen a cancelled extrusion's sketch without a nested camera event loop."""
    # In 26.3 the animated camera turn pumps events inside setEdit. A quick
    # Leave Sketch or document close can then destroy the editor mid-entry.
    view = gdoc.activeView()
    toggle = getattr(view, "setAnimationEnabled", None)
    from . import asmincontext
    if toggle is None or not getattr(view, "isAnimationEnabled", lambda: False)():
        return asmincontext.open_page(sketch)
    toggle(False)
    try:
        return asmincontext.open_page(sketch)
    finally:
        try:
            toggle(True)
        except Exception as exc:
            _fw_log("featureflow.cancel.restoreAnimation", exc)


class _ReturnToSketch:
    """Remember only new Pad/Pocket transactions launched from an open sketch."""

    def __init__(self):
        self.pending = {}

    def remember(self, sketch):
        feature = editobj.of(Gui.ActiveDocument.getInEdit())
        if feature is None or feature.TypeId not in ("PartDesign::Pad", "PartDesign::Pocket"):
            return
        profile = feature.Profile
        if isinstance(profile, tuple):
            profile = profile[0]
        if profile is sketch and feature.Document is sketch.Document:
            self.pending[sketch.Document.Name] = (sketch.Name, sketch, feature.Name)

    def slotCommitTransaction(self, doc):
        self.pending.pop(doc.Name, None)

    def slotDeletedDocument(self, doc):
        self.pending.pop(doc.Name, None)

    def slotAbortTransaction(self, doc):
        entry = self.pending.pop(doc.Name, None)
        if entry is None:
            return
        # Cancel removes the temporary feature before aborting its transaction.
        # Wait until the old task dialog has been destroyed before entering edit.
        name, sketch, feature = entry

        def resume():
            try:
                from . import asmincontext
                if (not asmincontext.in_front(doc) or doc.getObject(name) is not sketch or
                        doc.getObject(feature) is not None or Gui.Control.activeDialog() or
                        not asmincontext.at_rest() or
                        QtWidgets.QApplication.activeModalWidget() is not None):
                    return
                _resume_sketch(Gui.ActiveDocument, sketch)
            except Exception as exc:
                _fw_log("featureflow.cancel.resume", exc)
        QtCore.QTimer.singleShot(100, resume)


_return_to_sketch = _ReturnToSketch()
App.addDocumentObserver(_return_to_sketch)


_pending_profiles = {}


def handing_off(sketch):
    """The temporary selection of a profile between sketch exit and Pad or Pocket."""
    return any(obj is sketch for obj in _pending_profiles.values())


_launch_ticket = None


FIRST_TRY_MS = 0       # speed053: the first look as soon as the events queued by the sketch close have run
RETRY_MS = 25          # then every 25 ms while the sketch's panel is still there (two seconds at most, as before)


def _start_when_free(native, tries=80, profile=None, replace=False):
    """pkg108: the feature command runs once the sketch's task panel is really gone (on the PC a
    0 ms timer still found it there and FreeCAD crashed in the new command, pmsw2 Helix Boss);
    go() checks that the panel is gone before it starts anything, so it may look early.
    speed053: first look at 0 ms, then every 25 ms (was a fixed 100 ms wait, then every 100 ms), two seconds at most."""
    global _launch_ticket
    ticket = _launch_ticket = object()
    doc, gui = App.ActiveDocument, Gui.ActiveDocument
    if doc is None or gui is None:
        return
    try:
        name = doc.Name
        allowed_wait = bool(Gui.Control.activeDialog())
        expected = [(item.Object, tuple(item.SubElementNames)) for item in Gui.Selection.getSelectionEx()]
    except Exception as error:
        _fw_log("featureflow.py:pending-owner", error)
        return
    if profile is not None:
        _pending_profiles[ticket] = profile

    from . import asmincontext

    def current():
        return (ticket is _launch_ticket and doc is App.ActiveDocument and gui is Gui.ActiveDocument
                and App.listDocuments().get(name) is doc and Gui.getDocument(name) is gui
                and asmincontext.at_rest() and QtWidgets.QApplication.activeModalWidget() is None
                and not QtCore.QCoreApplication.closingDown())

    def go():
        nonlocal tries
        waiting = False
        try:
            if not current():
                return
            if Gui.Control.activeDialog() or getattr(doc, "Recomputing", False):
                if allowed_wait and tries > 0:
                    tries -= 1
                    schedule()
                    waiting = True
                return
            selection = Gui.Selection.getSelectionEx()
            if len(selection) != len(expected) or any(
                    s.Object is not obj or tuple(s.SubElementNames) != subs
                    for s, (obj, subs) in zip(selection, expected)):
                return
            asmincontext.begin()
            from . import editrescue
            editrescue.arm()
            if replace:
                if not run(native) and current() and not Gui.Control.activeDialog():
                    Gui.runCommand(native, 0)
            elif profile is None:
                from . import contours
                contours.quiet_start(native, [s.Object for s in selection if s.Object.isDerivedFrom("Sketcher::SketchObject")])
                Gui.runCommand(native, 0)
            elif (len(selection) == 1 and selection[0].Object is profile
                  and profile.Document.getObject(profile.Name) is profile and current()):
                from . import contours, pmkeys
                contours.quiet_start(native, [profile])
                pmkeys.run_extrusion(native, profile)
                try:
                    _return_to_sketch.remember(profile)
                except Exception as exc:
                    _fw_log("featureflow.cancel.remember", exc)
        except Exception as error:
            _fw_log("featureflow.py:pending-command", error)
            App.Console.PrintWarning("FreeCAD: could not start %s. Check the sketch and try again.\n" % native)
        finally:
            if not waiting:
                _pending_profiles.pop(ticket, None)

    def schedule(first=False):
        try:
            QtCore.QTimer.singleShot(FIRST_TRY_MS if first else RETRY_MS, go)
        except Exception:
            _pending_profiles.pop(ticket, None)
            raise

    schedule(first=True)


# --------------------------------------------------------------------------- keys
def _on_key(action, event):
    """A key the user gave to a feature or to Sketch does what its button does. FreeCAD puts the key on its own command,
    which wanted a sketch or an active body first and said so in a box."""
    if not isinstance(action, QtGui.QAction) or event.isAmbiguous() or not action.isEnabled():
        return False
    native = action.objectName().removeprefix("SWKey_")
    if not (native in FEATURES or sketchstart.handles(native)) or App.ActiveDocument is None or Gui.Control.activeDialog():
        return False
    QtCore.QTimer.singleShot(0, lambda: run(native) or Gui.runCommand(native, 0))
    return True


def _watch_keys():
    if getattr(App, "GuiUp", False):
        from . import events
        events.register("featureflow.keys", (QtCore.QEvent.Shortcut,), _on_key)


_watch_keys()
