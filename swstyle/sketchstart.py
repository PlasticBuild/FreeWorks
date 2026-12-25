# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks-style start of a sketch.

In SolidWorks, Sketch with nothing selected shows the three default planes and
waits: the next click on a plane or a flat face starts the sketch there and
turns the view to look straight at it; a click on an existing sketch edits it.
FreeCAD instead opens a list of planes and accepts only those. This module
puts up the SolidWorks "Edit Sketch" panel, draws the Front, Top and Right
planes the SolidWorks way (see-through, sized to the part, orange under the
mouse), and hands the first valid pick to PartDesign_NewSketch, which attaches
the sketch and turns the view normal to it.

A new sketch left with nothing in it is not kept, as in SolidWorks: when its edit ends (Exit
Sketch, the red X, Esc) and it has no geometry, no external references, no relations and nothing
built on it, it is deleted in its own undo step.
"""
from . import editobj, viewpixel

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

import re

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtGui, QtWidgets

try:
    from pivy import coin
except ImportError:  # No Coin bindings: fall back to FreeCAD's own origin planes.
    coin = None

NATIVE = "PartDesign_NewSketch"
PLANES = {"App::Plane", "PartDesign::Plane"}
SKETCH = "Sketcher::SketchObject"

# SolidWorks plane name, FreeCAD origin role, in-plane axes (u, v). FreeCAD's
# Z points up, so its XY plane is the one SolidWorks calls Top.
DEFAULT_PLANES = (
    ("Front Plane", "XZ_Plane", (0, 2)),
    ("Top Plane", "XY_Plane", (0, 1)),
    ("Right Plane", "YZ_Plane", (1, 2)),
)
PLANE_FILL = (0.62, 0.72, 0.86)
PLANE_EDGE = (0.30, 0.42, 0.62)
HOVER_FILL = (1.00, 0.62, 0.20)
HOVER_EDGE = (0.95, 0.45, 0.05)
# sketchmsg2 (SOLIDWORKS 2024 shots 30, 30b): outlines only, light blue, names in blue slanted letters inside
# a top corner, dotted dark lines where the planes cross; the plane under the pointer has an orange outline
SW_PLANE_EDGE = (0.36, 0.56, 0.93)
SW_PLANE_TEXT = (0.36, 0.56, 0.93)
SW_HOVER_EDGE = (1.00, 0.55, 0.10)
SW_CROSS = (0.25, 0.25, 0.25)
SW_CROSS_DARK = (0.72, 0.72, 0.72)     # review N3: the dark grey vanished on the Dark background


def _sw_details():
    try:
        from . import sketchdetails
        return sketchdetails.on()
    except Exception:
        return True       # review N5: same fallback as the other switch readers

_active = None


# Sketch tools that draw: clicked with no sketch open they ask for a plane or
# face first, as in SolidWorks (fillet/chamfer need existing geometry).
DRAW_EXCLUDE = {"Sketcher_CreateFillet", "Sketcher_CreateChamfer"}
# SolidWorks' Extrude/Revolve started with nothing selected (1000-hour recordings, batch 4)
FEATURE_MESSAGE = ("Select:\n"
                   "1) A plane or a planar face on which to sketch the feature cross-section.\n"
                   "2) An existing sketch to use for the feature.")
# features that wait for a sketch the SolidWorks way: (PropertyManager title, icon)
FEATURES = {
    "PartDesign_Pad": ("Boss-Extrude", "FEATURES_EXTRUDE_BOSS"),
    "PartDesign_Pocket": ("Cut-Extrude", "FEATURES_EXTRUDE_CUT"),
    "PartDesign_Revolution": ("Revolve", "FEATURES_REVOLVED_BOSS_BASE"),
    "PartDesign_Groove": ("Cut-Revolve", "FEATURES_REVOLVED_CUT"),
    "PartDesign_AdditiveHelix": ("Helix Boss", "FEATURES_SWEPT_BOSS"),      # sweep: pkg92
    "PartDesign_SubtractiveHelix": ("Helix Cut", "FEATURES_SWEPT_CUT"),
}
DRAW_MESSAGE = ("Select a plane or a flat face on which to create a sketch "
                "for the entity, or an existing sketch.")


def handles(native):
    return native == NATIVE


# FreeWorks' own Python sketch tools (pysketch) that edit what is drawn rather than draw
FREEWORKS_NOT_DRAWN = ("FreeWorks_Trim", "FreeWorks_Extend", "FreeWorks_Split", "FreeWorks_Fillet", "FreeWorks_Chamfer", "FreeWorks_Offset",
                       "FreeWorks_Mirror", "FreeWorks_Convert", "FreeWorks_Sketch")


def _sheet_in_front():
    """A drawing sheet (TechDraw page) window is the active one."""
    try:
        mdi = Gui.getMainWindow().findChild(QtWidgets.QMdiArea)
        sw = mdi.activeSubWindow() if mdi is not None else None
        w = sw.widget() if sw is not None else None
        return w is not None and "MDIViewPage" in w.metaObject().className()
    except Exception as _fw_err:
        _fw_log("sketchstart.py:95", _fw_err)
        return False


def is_draw_tool(native):
    if not native or native in DRAW_EXCLUDE:
        return False
    if native.startswith(("FreeWorks_Draw", "FreeWorks_TDX_")):
        return False            # drawing commands (sheet tools, BOM, Note, tables, Drawing Tools): no part sketch
        # (case 1625: BIM View, FreeWorks_TDX_ArchView, made a Body as if it were a sketch tool)
    if native.startswith("FreeWorks_"):
        return not native.startswith(FREEWORKS_NOT_DRAWN)
    return native.startswith("Sketcher_Create")


def draw_enabled(native):
    """A drawing tool with no sketch open: live, it starts a sketch first."""
    if not is_draw_tool(native) or App.ActiveDocument is None or _sheet_in_front():
        return False
    try:
        if Gui.Control.activeDialog():
            return False
        from . import asmincontext
        return asmincontext.at_rest()
    except Exception as _fw_err:
        _fw_log("sketchstart.py:119", _fw_err)
        return False


def run_draw(native):
    """Line, Rectangle... with no sketch open. Returns True when handled here."""
    if not draw_enabled(native):
        return False
    from . import asmincontext
    try:
        selection = asmincontext.picks()
    except Exception:
        selection = []
    if selection:
        entry = selection[-1]
        obj = entry.Object
        subs = [s for s in entry.SubElementNames if s]
        sub = subs[-1] if subs else ""
        if obj.TypeId == SKETCH and not sub:
            _edit_existing(obj, native)
            return True
        if (obj.TypeId in PLANES and not sub) or (sub.startswith("Face") and _is_flat(obj, sub)):
            _sketch_on(obj, sub, native)
            return True
        Gui.Selection.clearSelection()  # Not something to sketch on: ask.
    body = _body()
    if body is None:
        return False
    asmincontext.begin()
    Gui.Control.showDialog(PlanePicker(body, message=DRAW_MESSAGE, tool=native))
    return True


def _no_profile(native, selection):
    """Extrude and Revolve with only round faces or edges of a solid picked: they are no profile.
    FreeCAD takes them all the same: a round face extruded leaves only that face's own solid of the
    whole part, or cuts nothing but the part in two, and drawing one turned about an axis never ends."""
    if native not in ("PartDesign_Pad", "PartDesign_Pocket", "PartDesign_Revolution", "PartDesign_Groove"):
        return False
    for entry in selection:
        subs = [s for s in entry.SubElementNames if s]
        if not subs or entry.Object.isDerivedFrom("Sketcher::SketchObject") or \
                any(not s.startswith(("Face", "Edge")) or (s.startswith("Face") and _is_flat(entry.Object, s))
                    for s in subs):
            return False
        try:
            if not entry.Object.Shape.Solids:
                return False
        except Exception:
            return False
    return True


def run_feature(native):
    """Extrude, Cut, Revolve... with nothing picked and no sketch open: SolidWorks' PropertyManager
    shows the three planes and waits. A plane or flat face starts a sketch there and the feature
    follows once the sketch is closed with something in it; an existing sketch starts the feature
    on it. Returns True when handled here."""
    if native not in FEATURES or App.ActiveDocument is None:
        return False
    try:
        if Gui.Control.activeDialog():
            return False
        from . import asmincontext
        if not asmincontext.at_rest():
            return False
        selection = asmincontext.picks()
    except Exception:
        return False
    if selection:
        # SolidWorks with a plane or a flat face picked first: the feature opens a sketch on it
        # and follows when the sketch closes (FreeCAD would take the whole face as the profile:
        # ChatGPT 2A02, E12 mounting hole). Anything else picked is FreeCAD's own start.
        entry = selection[-1]
        obj = entry.Object
        subs = [s for s in entry.SubElementNames if s]
        sub = subs[-1] if subs else ""
        if len(selection) == 1 and len(subs) <= 1 and \
                ((obj.TypeId in PLANES and not sub) or (sub.startswith("Face") and _is_flat(obj, sub))):
            _sketch_on(obj, sub, feature=native)
            return True
        if not _no_profile(native, selection):
            return False
        from . import sketchedge
        if sketchedge.run(feature=native):
            return True                         # one edge: the sketch is drawn on a plane normal to it
    body = _body()
    if body is None:
        return False
    if selection:
        Gui.Selection.clearSelection()          # as with nothing picked: the page asks for a plane or a flat face
    title, icon = FEATURES[native]
    asmincontext.begin()
    Gui.Control.showDialog(PlanePicker(body, title=title, icon=icon, message=FEATURE_MESSAGE, feature=native))
    return True


def forget_resume(doc_name, name):
    """The feature was started by hand while the sketch was open: nothing to go on with."""
    if _empty is not None:
        _empty.resume.pop((doc_name, name), None)


def _feature_on(sketch, feature):
    """Use only the original sketch in the document that received the command."""
    doc, name = sketch.Document, sketch.Name
    if not _live(doc, name, sketch) or not _free(doc):
        return
    Gui.Selection.clearSelection()
    if not _live(doc, name, sketch) or not _free(doc):
        return
    from . import asmincontext
    asmincontext.pick(sketch)
    picked = Gui.Selection.getSelection()
    if len(picked) == 1 and picked[0] is sketch and _live(doc, name, sketch) and _free(doc):
        asmincontext.begin()
        from . import editrescue
        editrescue.arm()
        Gui.runCommand(feature, 0)


def _after_edit(sketch, tool=None, feature=None):
    if not tool and not feature:
        return
    doc, name, gui = sketch.Document, sketch.Name, Gui.ActiveDocument

    def go(tries):
        try:
            if not _live(doc, name, sketch) or gui is None or Gui.ActiveDocument is not gui:
                return
            edit = gui.getInEdit()
            if edit is None:
                if tries and not Gui.Control.activeDialog():
                    QtCore.QTimer.singleShot(100, lambda: go(tries - 1))
                return
            if (editobj.of(edit) is not sketch or QtWidgets.QApplication.activeModalWidget() is not None
                    or QtCore.QCoreApplication.closingDown()):
                return
            if feature and _empty is not None:
                _empty.resume[doc.Name, name] = (sketch, feature)
            if tool:
                Gui.runCommand(tool, 0)
        except Exception as error:
            _fw_log("sketchstart.py:after-edit", error)
    QtCore.QTimer.singleShot(100, lambda: go(19))


def _edit_existing(obj, tool):
    doc, name = obj.Document, obj.Name
    if not _live(doc, name, obj) or not _free(doc):
        return
    Gui.Selection.clearSelection()
    if _live(doc, name, obj) and _free(doc):
        from . import asmincontext
        asmincontext.open_page(obj)
        if _live(doc, name, obj):
            _after_edit(obj, tool)


def _sketch_on(obj, sub, tool=None, feature=None):
    """Bind continuation to the one new sketch on this plane or face."""
    doc, name = obj.Document, obj.Name
    if not _live(doc, name, obj) or not _free(doc):
        return
    Gui.Selection.clearSelection()
    if not _live(doc, name, obj) or not _free(doc):
        return
    from . import asmincontext, editrescue
    if doc is not App.ActiveDocument:
        sketch = asmincontext.new_sketch(obj, sub)
        _after_edit(sketch, tool, feature)
        return
    if sub:
        Gui.Selection.addSelection(doc.Name, name, sub)
    else:
        Gui.Selection.addSelection(doc.Name, name)
    if not _live(doc, name, obj) or not _free(doc):
        return
    before = {o.Name for o in doc.Objects if o.TypeId == SKETCH} if tool or feature else None
    editrescue.arm()
    Gui.runCommand(NATIVE, 0)
    if before is not None and _live(doc, name, obj):
        made = [o for o in doc.Objects if o.TypeId == SKETCH and o.Name not in before]
        if len(made) == 1:
            _after_edit(made[0], tool, feature)


def run(native):
    """Returns True when the pick mode was started here."""
    if native != NATIVE or App.ActiveDocument is None:
        return False
    try:        # assemblies: a part edited in context with another component's face picked
        from . import asmextref
        if asmextref.toolbar_sketch():
            return True
    except Exception as error:
        App.Console.PrintLog("FreeCAD: in-context sketch: %s\n" % error)
    from . import asmincontext
    if asmincontext._front() is not None:
        _run_in_part()
        return True
    try:
        if Gui.Control.activeDialog():
            return False
        gdoc = Gui.ActiveDocument
        if gdoc is not None and gdoc.getInEdit() is not None:
            return False
        if Gui.Selection.getSelectionEx():
            from . import sketchedge
            if sketchedge.run():
                return True         # an edge: a plane normal to it at its end, and the sketch on that
            if not _only_curved_faces():
                return False  # Something picked first: FreeCAD starts on it directly.
            # A curved face picked first: SolidWorks keeps the Edit Sketch box open and waits
            # for a plane or planar face (no "No planar support" error box).
            Gui.Selection.clearSelection()
    except Exception:
        return False
    body = _body()
    if body is None:
        return False
    panel = PlanePicker(body, message=sketch_message())
    Gui.Control.showDialog(panel)
    return True


def _run_in_part():
    """Sketch while a part is edited in the assembly in front. FreeCAD's own command is not for there
    (asmincontext.new_sketch)."""
    from . import asmincontext
    if Gui.Control.activeDialog() or not asmincontext.at_rest():
        return
    selection = asmincontext.picks()
    if selection:
        obj, subs = selection[-1].Object, [s for s in selection[-1].SubElementNames if s]
        sub = subs[-1] if subs else ""
        if obj.TypeId == SKETCH and not sub.startswith("Face"):
            _edit_existing(obj, None)
            return
        if (obj.TypeId in PLANES and not sub) or (sub.startswith("Face") and _is_flat(obj, sub)):
            _sketch_on(obj, sub)
            return
        from . import sketchedge
        if sub.startswith("Edge") and sketchedge.run():
            return              # an edge: a plane normal to it at its end, and the sketch on that
    Gui.Selection.clearSelection()
    asmincontext.begin()
    Gui.Control.showDialog(PlanePicker(asmincontext._front()[2], message=sketch_message()))


def _only_curved_faces():
    """The selection is faces only, and none of them is flat (a cylinder's side, a fillet...)."""
    faces = 0
    for sel in Gui.Selection.getSelectionEx():
        names = sel.SubElementNames
        if not names:
            return False
        for name in names:
            if not name.startswith("Face"):
                return False
            try:
                face = sel.Object.getSubObject(name)
                if face.findPlane() is not None:
                    return False
            except Exception:
                return False
            faces += 1
    return faces > 0


def waiting():
    """The plane/face picker PropertyManager while it is still waiting (nothing started yet)."""
    p = _active
    try:
        if p is not None and not p.done and p._alive() and Gui.Control.activeDialog():
            return p
    except Exception as _fw_err:
        _fw_log("sketchstart.py:275", _fw_err)
    return None


def view3d():
    """The active document's 3D view: its active view, or its first 3D view when the active one is
    not (a command started from a menu while a drawing or another window has the focus)."""
    gdoc = Gui.ActiveDocument
    if gdoc is None:
        return None
    view = gdoc.ActiveView
    if view is not None and hasattr(view, "getSceneGraph"):
        return view
    try:
        for v in gdoc.mdiViewsOfType("Gui::View3DInventor"):
            if hasattr(v, "getSceneGraph"):
                return v
    except Exception as _fw_err:
        _fw_log("sketchstart.py:293", _fw_err)
    return None


def _body():
    """The active body; the only body is made active, a part with none gets one."""
    from . import asmincontext
    ctx = asmincontext._front()
    if ctx is not None:
        return ctx[2]
    doc = App.ActiveDocument
    view = view3d()
    try:
        body = view.getActiveObject("pdbody") if view is not None else None
    except Exception:
        body = None
    if body is not None:
        _FRESH_BODIES.pop((doc.Name, body.Name), None)
        return body
    bodies = [o for o in doc.Objects if o.TypeId == "PartDesign::Body"]
    if len(bodies) == 1:
        _FRESH_BODIES.pop((doc.Name, bodies[0].Name), None)
        try:
            view.setActiveObject("pdbody", bodies[0])
        except Exception as _fw_err:
            _fw_log("sketchstart.py:312", _fw_err)
        return bodies[0]
    if not bodies:
        solids = _imported(doc)
        if len(solids) == 1:
            return _take(doc, solids[0])
        gui = Gui.ActiveDocument
        from swfiles import asmpicture
        if asmpicture.shown(doc):
            Gui.Selection.clearSelection()      # the picture of a missing part can't be the base of the new body
        Gui.runCommand("PartDesign_Body", 0)
        try:
            if doc is not App.ActiveDocument or gui is not Gui.ActiveDocument:
                return None
            body = view.getActiveObject("pdbody")
            if body is None or body.Document is not doc or doc.getObject(body.Name) is not body:
                return None
            _remember_body(doc, body)
            return body
        except Exception as _fw_err:
            _fw_log("sketchstart.py:322", _fw_err)
            return None
    return None  # Several bodies and none active: let FreeCAD ask.


def _flat_at(obj, path):
    try:
        return obj.getSubObject(path).findPlane() is not None
    except Exception:
        return False            # no face


def _is_flat(obj, sub):
    try:
        face = obj.Shape.getElement(sub)
    except Exception as _fw_err:
        _fw_log("sketchstart.py:331", _fw_err)
        return False
    if face.ShapeType != "Face":
        return False
    if type(face.Surface).__name__ == "Plane":
        return True
    try:
        return face.findPlane() is not None
    except Exception as _fw_err:
        _fw_log("sketchstart.py:340", _fw_err)
        return False


_FRESH_BODIES = {}       # (document, name) -> original document, body and initial properties


def _live(doc, name, obj):
    from . import asmincontext
    return (doc is not None and obj is not None and asmincontext.in_front(doc)
            and any(item is doc for item in App.listDocuments().values())
            and doc.getObject(name) is obj and obj.Document is doc)


def _free(doc):
    from . import asmincontext
    return (asmincontext.in_front(doc) and asmincontext.at_rest()
            and not Gui.Control.activeDialog() and not QtCore.QCoreApplication.closingDown()
            and QtWidgets.QApplication.activeModalWidget() is None
            and not getattr(doc, "Recomputing", False) and not getattr(doc, "Restoring", False))


def _mark(obj):
    """Even a geometrically empty object can contain information worth keeping."""
    if (obj.ExpressionEngine or getattr(obj, "Label2", "")
            or any("Dynamic" in (obj.getPropertyStatus(prop) or ()) for prop in obj.PropertiesList)):
        return None
    return (obj.Label, tuple(obj.PropertiesList), str(obj.Placement),
            str(getattr(obj, "MapMode", "")), str(getattr(obj, "AttachmentOffset", "")))


def _remove_owned(doc, name, obj, title, eligible):
    """One named removal, with a fresh undo step. Never probe history with Undo."""
    booking = None
    started = False
    try:
        if (not _live(doc, name, obj) or not _free(doc) or not doc.UndoMode or doc.RedoCount
                or doc.HasPendingTransaction or doc.getBookedTransactionID() or not eligible()):
            return False
        if not _live(doc, name, obj) or not _free(doc) or doc.HasPendingTransaction or doc.getBookedTransactionID():
            return False
        doc.openTransaction(title)
        booking = doc.getBookedTransactionID()
        if not booking:
            return False
        if (not _live(doc, name, obj) or not _free(doc) or doc.HasPendingTransaction
                or not eligible() or not _live(doc, name, obj) or doc.getBookedTransactionID() != booking):
            return False
        started = True
        doc.removeObject(name)
        if doc.getBookedTransactionID() != booking or doc.getObject(name) is not None:
            return False
        doc.commitTransaction()
        booking = None
        return True
    except Exception as error:
        _fw_log("sketchstart.py:remove-owned", error)
        return False
    finally:
        if booking:
            try:
                if (any(d is doc for d in App.listDocuments().values())
                        and doc.getBookedTransactionID() == booking
                        and (started or not doc.HasPendingTransaction)):
                    doc.abortTransaction()
            except Exception as error:
                _fw_log("sketchstart.py:retire-step", error)


def _bare_body(body):
    if (body.TypeId != "PartDesign::Body" or body.Group or body.Tip is not None
            or body.InList or getattr(body, "BaseFeature", None) is not None):
        return False
    origin = body.Origin
    if origin is None or origin.TypeId != "App::Origin":
        return False
    if any(o is not origin for o in body.OutList) or any(o is not body for o in origin.InList):
        return False
    # Removing a body can also remove its origin and default axes or planes.
    for child in origin.OutList:
        if (child.TypeId not in ("App::Line", "App::Plane", "App::Point")
                or child.Document is not body.Document or child.ExpressionEngine
                or any(link is not origin for link in child.InList)):
            return False
    return True


def _body_mark(body):
    origin = body.Origin
    mark = _mark(body)
    if mark is None or origin is None or not _bare_body(body):
        return None
    # Require the same native members, with their original properties.
    objects = [origin] + list(origin.OutList)
    members = tuple((obj, _mark(obj)) for obj in objects)
    return None if any(state is None for _, state in members) else (mark, members)


def _remember_body(doc, body):
    try:
        mark = _body_mark(body)
        if mark is not None and _live(doc, body.Name, body):
            _FRESH_BODIES[doc.Name, body.Name] = (doc, body, mark)
    except Exception as error:
        _fw_log("sketchstart.py:remember-body", error)


def _drop_after_cancel(doc_name, name, original):
    key = (doc_name, name)
    if _TAKEN.get(key) is original:
        _give_back(original)
        return
    entry = _FRESH_BODIES.get(key)
    if entry is None or entry[1] is not original:
        return
    _retire_body(_FRESH_BODIES.pop(key), name)


def _retire_body(entry, name):
    doc, body, mark = entry
    def eligible():
        now = _body_mark(body)
        return (now is not None and now[0] == mark[0] and len(now[1]) == len(mark[1])
                and all(a is b and old == new for (a, old), (b, new) in zip(mark[1], now[1])))

    if not _taken_back(doc, name, body, None, eligible, (NEW_BODY,)) and \
            not _remove_owned(doc, name, body, "Delete empty body", eligible):
        _fw_log("sketchstart.py:body-kept", "Could not establish exclusive ownership of an empty body")


def _new_sketch(sketch):
    """Capture the new sketch before drawing or placing the first wizard point."""
    try:
        doc = sketch.Document
        if sketch.TypeId != SKETCH or not _live(doc, sketch.Name, sketch) or not _blank(sketch):
            return None
        mark = _mark(sketch)
        parents = list(sketch.InList)
        if mark is None or len(parents) > 1:
            return None
        body = parents[0] if parents else None
        body_entry = _FRESH_BODIES.pop((doc.Name, body.Name), None) if body is not None else None
        return (doc, sketch.Name, sketch, mark, body, body_entry)
    except Exception as error:
        _fw_log("sketchstart.py:new-sketch", error)
        return None


AUTO_REFS = "FreeWorksAutoRefs"     # fwsketch.references' list of the references it added itself


def discard(record, positions=False, under=None):
    """The caller must own this particular sketch. Only explicit wizard Cancel may discard points.
    under: the Undo steps below the one the sketch was made in, to take that one back when nothing came after it."""
    if record is None:
        return False
    doc, name, sketch, mark, body, body_entry = record

    def eligible():
        now = _mark(sketch)
        if positions and now is not None and mark is not None:
            # placing a hole at an edge or a center notes the reference it added (fwsketch.references)
            now = (now[0], tuple(p for p in now[1] if p in mark[1] or p != AUTO_REFS)) + now[2:]
        if sketch.TypeId != SKETCH or now != mark:
            return False
        if body is None:
            if sketch.InList:
                return False
        elif (not _live(doc, body.Name, body) or len(sketch.InList) != 1
              or sketch.InList[0] is not body):
            return False
        if not positions:
            return _blank(sketch)
        # Never remove profiles, external references or a sketch picture as hole positions. A reference that
        # only holds a position (the rim of the round face clicked at its center) goes with the positions.
        import Part
        return (_holds_positions_only(sketch) and all(isinstance(g, Part.Point) for g in sketch.Geometry)
                and not _has_picture(sketch))

    if not (under is not None and _taken_back(doc, name, sketch, under, eligible)) and \
            not _remove_owned(doc, name, sketch, "Discard hole positions" if positions else "Delete empty sketch",
                              eligible):
        return False
    if body_entry is not None and body_entry[1] is body and doc is App.ActiveDocument:
        try:
            _retire_body(body_entry, body.Name)
        except Exception as error:
            _fw_log("sketchstart.py:after-sketch", error)
    return True


NEW_BODY = "Add a Body"     # FreeCAD's name for the step


def _taken_back(doc, name, obj, under, eligible, steps=None):
    """The step obj was made in is the last one: undone, so that nothing of it stays on the Undo list."""
    try:
        from . import sketchexit
        return (_live(doc, name, obj) and _free(doc) and bool(eligible())
                and sketchexit.undo_new(doc, name, steps or sketchexit.CREATED_BY, under))
    except Exception as error:
        _fw_log("sketchstart.py:taken-back", error)
        return False


def _holds_positions_only(sketch):
    """True when every external reference of the sketch is used by a relation of its points."""
    count = sum(len(subs) for _obj, subs in sketch.ExternalGeometry)
    if not count:
        return True
    used = {index for c in sketch.Constraints for index in (c.First, c.Second, c.Third)}
    return all(-3 - k in used for k in range(count))


def _has_picture(sketch):
    return any(getattr(o, "SWSketch", None) is sketch for o in sketch.Document.Objects
               if o.TypeId == "Image::ImagePlane")


def _blank(sketch):
    if sketch.Geometry or sketch.ExternalGeometry or sketch.Constraints:
        return False
    if _has_picture(sketch):
        return False                    # a Sketch Picture is in it (kept, as SolidWorks)
    return all(parent.TypeId == "PartDesign::Body" for parent in sketch.InList)


class _EmptySketches:
    """One fresh sketch, one first edit, one possible blank-sketch cleanup."""

    def __init__(self):
        self.fresh = {}
        self.entries = {}
        self.resume = {}
        self.resets = {}
        self.positions = {}
        self.under = {}         # the Undo steps there were as the sketch was made

    def _forget(self, key):
        self.under.pop(key, None)
        self.fresh.pop(key, None)
        self.entries.pop(key, None)
        self.resume.pop(key, None)
        self.resets.pop(key, None)

    def slotCreatedObject(self, obj):
        if getattr(obj, "TypeId", None) != SKETCH or getattr(obj.Document, "Restoring", False):
            return
        key = (obj.Document.Name, obj.Name)
        self._forget(key)
        self.fresh[key] = obj
        self.under[key] = list(obj.Document.UndoNames)[1 if obj.Document.HasPendingTransaction else 0:]

        def expire():
            if self.fresh.get(key) is obj and key not in self.entries:
                self.fresh.pop(key, None)

        QtCore.QTimer.singleShot(0, expire)

    def slotInEdit(self, view_provider):
        obj = getattr(view_provider, "Object", None)
        if getattr(obj, "TypeId", None) != SKETCH:
            return
        key = (obj.Document.Name, obj.Name)
        if key in self.resets or key in self.entries:
            self._forget(key)  # an old reset must not act after reopening the same sketch
        if self.fresh.get(key) is obj:
            self.entries[key] = _new_sketch(obj)

    def slotDeletedObject(self, obj):
        name = getattr(obj, "Name", None)
        if not name or not getattr(obj, "Document", None):
            return
        key = (obj.Document.Name, name)
        self._forget(key)
        self.positions.pop(key, None)
        _FRESH_BODIES.pop(key, None)
        _TAKEN.pop(key, None)

    def _invalidate(self, doc, but=None):
        """but: the sketch that is open and stays known as new, with the feature that goes on with it."""
        name = getattr(doc, "Name", None)
        if name:
            own = (self.fresh, self.entries, self.resume, self.under, self.positions)
            for index in own + (self.resets, _FRESH_BODIES, _TAKEN):
                for key in list(index):
                    if key[0] == name and (key[1] != but or not any(index is d for d in own)):
                        index.pop(key, None)

    def slotDeletedDocument(self, doc):
        self._invalidate(doc)

    def slotAbortTransaction(self, doc):
        for key, body in list(_TAKEN.items()):
            if key[0] == doc.Name:
                given_up(body)

    def slotStartSaveDocument(self, doc, filename):
        self._invalidate(doc)

    def slotStartRestoreDocument(self, doc):
        self._invalidate(doc)

    def slotFinishRestoreDocument(self, doc):
        self._invalidate(doc)

    def slotUndoDocument(self, doc):
        from . import sketchexit
        if not sketchexit.undoing(doc):
            # Ctrl+Z on a line of the new sketch: the sketch is still the same new one
            sketch = sketchexit.sketch_in_edit()
            here = sketch is not None and sketch.Document is doc and self.fresh.get((doc.Name, sketch.Name)) is sketch
            self._invalidate(doc, sketch.Name if here else None)

    slotRedoDocument = slotUndoDocument

    def slotResetEdit(self, view_provider):
        try:
            obj = view_provider.Object
            key = (obj.Document.Name, obj.Name)
        except Exception:
            return
        if self.fresh.get(key) is obj or key in self.resume:
            ticket = self.resets[key] = object()
            # one turn later than sketchexit, which takes FreeCAD's rebuild step off the Undo list
            QtCore.QTimer.singleShot(0, lambda: QtCore.QTimer.singleShot(0, lambda: self._check(key, obj, ticket)))

    def _check(self, key, sketch, ticket):
        if self.resets.get(key) is not ticket:
            return
        entry = self.entries.get(key) if self.fresh.get(key) is sketch else None
        resume, under = self.resume.get(key), self.under.get(key)
        self._forget(key)
        try:
            doc = App.listDocuments().get(key[0])
            if not _live(doc, key[1], sketch) or not _free(doc):
                return
            if _blank(sketch):
                from . import sketchedge
                if sketchedge.given_up(sketch):
                    return              # the plane made with it went too
                if entry is not None and entry[2] is sketch:
                    discard(entry, under=under)
            elif resume is not None and resume[0] is sketch:
                _feature_on(sketch, resume[1])
        except Exception as error:
            _fw_log("sketchstart.py:reset-owner", error)


def remember_positions(sketch):
    """Called only after the wizard has identified one newly created sketch."""
    if _empty is None:
        return
    key = (sketch.Document.Name, sketch.Name)
    record = _empty.entries.get(key)
    if record is None or record[2] is not sketch:
        record = _new_sketch(sketch)
    _empty.positions[key] = (sketch, record)


def positions(sketch, release=False):
    if sketch is None or _empty is None:
        return None
    try:
        key = (sketch.Document.Name, sketch.Name)
        entry = _empty.positions.get(key)
        if entry is not None and entry[0] is sketch:
            if release:
                _empty.positions.pop(key, None)
            return entry
    except Exception as error:
        _fw_log("sketchstart.py:position-owner", error)
    return None


_empty = None


def left_blank(doc, name):
    """The red X: a new sketch with nothing in it goes now, as it does a moment after Exit Sketch."""
    key, sketch = (doc.Name, name), doc.getObject(name)
    if _empty is not None and sketch is not None and key in _empty.resets and _blank(sketch):
        _empty._check(key, sketch, _empty.resets[key])


def install():
    """Start throwing away new sketches that are left empty. Safe to call more than once."""
    global _empty
    if not getattr(App, "GuiUp", False) or not hasattr(Gui, "addDocumentObserver"):
        return      # FreeCADCmd (console mode): no sketches to edit, and a headless import must not fail
    if _empty is None:
        _empty = _EmptySketches()
        App.addDocumentObserver(_empty)
        Gui.addDocumentObserver(_empty)


class _Observer:
    def __init__(self, picker):
        self.picker = picker

    def addSelection(self, doc, obj, sub, pnt):
        QtCore.QTimer.singleShot(0, self.picker.picked)


MESSAGE = ("Select:\n"
           "1) A plane or a flat face on which to create a sketch.\n"
           "2) An existing sketch to edit.")


# sketchmsg-1218: SOLIDWORKS 2024's Edit Sketch box (Sketch with nothing picked) says exactly this, in the
# Message and on the status bar (solidworks-study shot 30, FINDINGS "Sketch tab > Sketch with nothing picked").
# A flat face or an existing sketch is still taken, as SOLIDWORKS also does. Switch Mod/FreeWorks
# SketchMessageSW (default on); off = the older two-line text above.
MESSAGE_SW = "Select a plane on which to create a sketch for the entity."


def sketch_message():
    try:
        from . import paths
        if not paths.params().GetBool("SketchMessageSW", True):
            return MESSAGE
    except Exception:
        pass
    return MESSAGE_SW


# --------------------------------------------------------------------------- an imported part
# SolidWorks: an imported solid is a body of the part, so a sketch, a boss or a cut goes on it at once. FreeCAD keeps
# it beside the bodies: a picked face gave its box "Active Body Required", and with nothing picked an empty body was
# made beside the solid, so a cut had nothing to cut. The solid becomes the body's base first, as for Fillet or Dome.
_TAKEN = {}              # (document, body) names -> body made around an imported solid for a page that can be cancelled


def _imported(doc, picked=False):
    """The imported solids a sketch or a feature can go on: shown, plain, used by nothing. picked: those picked now,
    also beside a body. Else none in a part that has a body with something in it, a weldment or an assembly."""
    from . import solidbody
    try:
        if any(o.TypeId.startswith("Assembly::") for o in doc.Objects):
            return []
        if picked:
            chosen = [entry.Object for entry in Gui.Selection.getSelectionEx(doc.Name)]
            return [o for o in doc.Objects if o in chosen and _plain_solid(o)] or \
                [o for o in [solidbody.stands_on(q) for q in chosen] if o is not None and _plain_solid(o)][:1]
        if any(o.TypeId == "PartDesign::Body" and not _bare_body(o) and not solidbody._cam_tool(o) for o in doc.Objects):
            return []
        out = [o for o in doc.Objects if _plain_solid(o)]
        if any(o.TypeId.endswith("Python") for o in solidbody.loose_solids(doc)):
            return []           # structural members and other solids of this add-on have tools of their own
        return out
    except Exception as error:
        _fw_log("sketchstart.py:imported", error)
        return []


def _plain_solid(o):
    from . import solidbody
    if not solidbody.is_repeat(o) and (o.TypeId.startswith(solidbody._SKIP) or o.TypeId.endswith("Python")
                                       or not hasattr(o, "Shape")):
        return False
    if o.ViewObject is None or not solidbody.shown(o) or not solidbody._solid(o):
        return False
    return not solidbody.used(o) and not solidbody._in_cam_job(o)


def _take(doc, solid):
    """The body around solid, the picks moved onto it. An empty body that is there already is used."""
    from . import solidbody
    empty = [o for o in doc.Objects if o.TypeId == "PartDesign::Body" and _bare_body(o)]
    body = solidbody.adopt(doc, solid, body=empty[0] if len(empty) == 1 else None)
    if body is None:
        return None
    solidbody.move_picks(body, solid)
    _TAKEN[doc.Name, body.Name] = body
    return body


def given_up(body):
    """A page on this body was cancelled: when the body was made for it, it goes again once the page is closed."""
    try:
        doc_name, name = body.Document.Name, body.Name
        if _TAKEN.get((doc_name, name)) is body:
            QtCore.QTimer.singleShot(0, lambda: _drop_after_cancel(doc_name, name, body))
    except Exception as error:
        _fw_log("sketchstart.py:given-up", error)


def give_up_taken(body):
    """True when an imported solid became this body for the page that is given up. The caller takes that step back."""
    if body is None or _TAKEN.get((body.Document.Name, body.Name)) is not body:
        return False
    del _TAKEN[body.Document.Name, body.Name]
    return True


def _give_back(body):
    """Cancel leaves nothing: the solid is as it was imported."""
    try:
        doc = body.Document
        if not _live(doc, body.Name, body) or not _free(doc) or doc.HasPendingTransaction:
            return              # an open page rebuilds its preview: not given up
        _TAKEN.pop((doc.Name, body.Name), None)
        if list(doc.UndoNames[:1]) == ["Body"]:
            from . import simplefeature
            simplefeature._undo_adopt(doc, body, "")
    except Exception as error:
        _fw_log("sketchstart.py:give-back", error)


def take_imported(native):
    """Before a sketch or a feature made from one starts: the imported solid it goes on becomes the part's body.
    True when there are several and the page that asks for one is open; it starts native again."""
    doc = App.ActiveDocument
    try:
        gui = Gui.ActiveDocument
        if doc is None or gui is None or gui.getInEdit() is not None or Gui.Control.activeDialog() or view3d() is None \
                or _sheet_in_front():
            return False
    except Exception as error:
        _fw_log("sketchstart.py:take-imported", error)
        return False
    solids = _imported(doc, picked=True) or _imported(doc)
    if len(solids) == 1:
        _take(doc, solids[0])
        return False
    if not solids:
        return False
    Gui.Selection.clearSelection()
    Gui.Control.showDialog(BodyPicker(doc, solids, native))
    return True


class PlanePicker:
    """The "Edit Sketch" PropertyManager that waits for a plane or face.

    Other features reuse it (the Hole Wizard asks for a face): planes=False
    takes flat faces only, and on_face(obj, sub) replaces the sketch start.
    """

    def __init__(self, body, title="Edit Sketch", icon="SKETCH_SKETCH",
                 message=MESSAGE, planes=True, on_face=None, tool=None, feature=None):
        self.body = body
        self.feature = feature  # feature to start on the picked sketch, or after the new one closes
        self.planes = planes
        self.on_face = on_face
        self.tool = tool  # sketch tool to start once the sketch is open
        self.asked = (title, icon, message, planes, on_face, tool, feature)
        self.done = False
        self.form = QtWidgets.QWidget()
        self.form.setWindowTitle("Message")
        # Read by propertymanager.py for the title row.
        self.form.setProperty("swstyle_pm_title", title)
        self.form.setProperty("swstyle_pm_icon", icon)
        if title == "Edit Sketch" and _sw_details():
            self.form.setProperty("swstyle_pm_noicon", True)     # sketchmsg2: SOLIDWORKS 2024 shot 30, no icon
        layout = QtWidgets.QVBoxLayout(self.form)
        layout.setContentsMargins(4, 4, 4, 4)
        text = QtWidgets.QLabel(self._message(message))
        text.setWordWrap(True)
        layout.addWidget(text)
        self.error = QtWidgets.QLabel("")
        self.error.setWordWrap(True)
        self.error.setStyleSheet("color: #c00000;")
        self.error.hide()
        layout.addWidget(self.error)
        self._saved = []
        self._show_planes()
        self.observer = _Observer(self)
        Gui.Selection.addObserver(self.observer)
        self._cleaned = False
        # closed from outside (Gui.Control.closeDialog() by another command or a script) runs neither
        # reject() nor accept(): the planes would stay drawn and the origin shown, so the next Zoom to
        # Fit zooms out to them
        self.form.destroyed.connect(lambda *args: self._cleanup())
        global _active
        _active = self

    # ---------------------------------------------------------------- planes
    def _show_planes(self):
        self.overlay = None
        if not self.planes:
            return
        if coin is None:
            self._show_origin()
            return
        try:
            self.overlay = PlaneOverlay(self.body, self._plane_picked)
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: plane display failed (%s)\n" % error)
            self.overlay = None
            self._show_origin()
        self._frame_planes()

    def _frame_planes(self):
        """A new, empty part opens zoomed in on the origin, so the planes ran off every edge of the view
        and it looked blank: SolidWorks shows the three planes whole to click. Zoom to them when the part
        has no solid yet (a part with a model keeps its view)."""
        try:
            shape = self.body.Shape
            if not shape.isNull() and shape.Volume > 1e-9:
                return
            viewpixel.fit(view3d())
        except Exception as _fw_err:
            _fw_log("sketchstart.py:510", _fw_err)

    def _show_origin(self):
        origin = getattr(self.body, "Origin", None)
        if origin is None:
            return
        for obj in [origin] + list(getattr(origin, "OriginFeatures", []) or []):
            vobj = getattr(obj, "ViewObject", None)
            if vobj is None:
                continue
            self._saved.append((obj, vobj.Visibility))
            try:
                vobj.Visibility = obj is origin or obj.TypeId in PLANES
            except Exception as _fw_err:
                _fw_log("sketchstart.py:524", _fw_err)

    def _restore_planes(self):
        if getattr(self, "overlay", None) is not None:
            self.overlay.remove()
            self.overlay = None
        for obj, visible in reversed(self._saved):
            try:
                obj.ViewObject.Visibility = visible
            except Exception as _fw_err:
                _fw_log("sketchstart.py:534", _fw_err)
        self._saved = []

    def _plane_picked(self, plane):
        if not self.done:
            self._start(plane, "")

    # ---------------------------------------------------------------- picks
    def _takes_edges(self):
        from . import sketchedge
        from . import asmincontext
        return self.planes and self.on_face is None and asmincontext.in_front(self.body.Document) and sketchedge.on()

    def _message(self, text):
        """SolidWorks' words: "a plane, a planar face or an edge on which to sketch"."""
        if not self._takes_edges():
            return text
        return re.sub(r"(a) plane or (a )?(planar|flat) face on which", r"\1 plane, a \3 face or an edge on which", text,
                      flags=re.IGNORECASE)

    def _start_on_edge(self, edge):
        from . import sketchedge

        def start():
            if not sketchedge.run(self.tool, self.feature, edge):
                Gui.Control.showDialog(PlanePicker(self.body, *self.asked))        # no plane there: ask again
        self._finish(start)

    def _alive(self):
        """False once the page's widgets are gone (closed any way, document closed)."""
        try:
            import shiboken6 as shiboken
        except ImportError:
            import shiboken2 as shiboken
        try:
            return shiboken.isValid(self.form) and shiboken.isValid(self.error)
        except Exception:
            return False

    def picked(self):
        if self.done:
            return
        if not self._alive():
            # The page went without _finish (its panel was closed from outside): stop listening.
            self.done = True
            self._cleanup()
            return
        from . import asmincontext
        try:
            selection = asmincontext.picks()
            elsewhere = not selection and bool(Gui.Selection.getSelectionEx())
        except Exception:
            return
        if elsewhere and self._other_component():
            return
        if not selection:
            return
        entry = selection[-1]
        obj = entry.Object
        subs = [s for s in entry.SubElementNames if s]
        sub = subs[-1] if subs else ""
        if self.planes and obj.TypeId == SKETCH and not sub.startswith("Face") and self.feature:
            feature = self.feature
            self._finish(lambda: _feature_on(obj, feature))
            return
        if self.planes and obj.TypeId == SKETCH and not sub.startswith("Face"):
            tool = self.tool

            self._finish(lambda: _edit_existing(obj, tool))
            return
        if self.planes and obj.TypeId in PLANES and not sub:
            self._start(obj, "")
            return
        if sub.startswith("Face") and _is_flat(obj, sub):
            self._start(obj, sub)
            return
        if sub.startswith("Edge") and self._takes_edges():
            from . import sketchedge
            edge = sketchedge.found()
            if edge is not None:
                self._start_on_edge(edge)
                return
        Gui.Selection.clearSelection()
        self.error.setText("That is not flat. Pick a plane, a flat face or a sketch."
                           if self.planes else "That is not flat. Pick a flat face.")
        self.error.show()

    def _other_component(self):
        """A pick outside the part that is edited in the assembly. A flat face of another component takes the sketch
        through a reference, as when it is picked before Sketch; anything else is refused."""
        from . import asmextref, asmtools
        asm, comp = asmtools.editing()[:2]
        picked = [(s.Object, sub) for s in Gui.Selection.getSelectionEx("", 0) for sub in s.SubElementNames or ()]
        ref = asmextref.ac.reference(asm, *picked[-1]) if picked and picked[-1][1] else None
        if ref is not None and ref[0] is comp:
            return False
        if ref is not None and self.on_face is None and self.planes and _flat_at(*picked[-1]):
            tool, feature = self.tool, self.feature

            def go_on():
                sketch = asmextref.toolbar_sketch()
                if sketch is not None:
                    _after_edit(sketch, tool, feature)
            self._finish(go_on)
            return True
        Gui.Selection.clearSelection()
        self.error.setText("That is not in the part. Pick a plane or a flat face of the part.")
        self.error.show()
        return True

    def _start(self, obj, sub):
        if self.on_face is not None:
            self._finish(lambda: self.on_face(obj, sub))
            return
        tool, feature = self.tool, self.feature

        self._finish(lambda: _sketch_on(obj, sub, tool, feature))

    def _owns_dialog(self):
        try:
            from . import pmmessage
            view = pmmessage._view_of(self.form)
            page = view.currentWidget() if isinstance(view, QtWidgets.QStackedWidget) else view
            return (pmmessage._is_view(view) and page is not None and page.isAncestorOf(self.form)
                    and _live(self.body.Document, self.body.Name, self.body) and Gui.Control.activeDialog())
        except Exception:
            return False

    def _finish(self, then):
        if self.done or not self._owns_dialog():
            return
        body = self.body
        doc, name = body.Document, body.Name
        self.done = True
        self._cleanup()
        if not self._owns_dialog():
            return
        Gui.Control.closeDialog()

        def proceed():
            try:
                if _live(doc, name, body) and _free(doc):
                    then()
            except Exception as error:
                _fw_log("sketchstart.py:picker-handoff", error)
        QtCore.QTimer.singleShot(0, proceed)

    def _cleanup(self):
        global _active
        if getattr(self, "_cleaned", False):
            return
        self._cleaned = True
        try:
            Gui.Selection.removeObserver(self.observer)
        except Exception as _fw_err:
            _fw_log("sketchstart.py:622", _fw_err)
        self._restore_planes()
        if _active is self:
            _active = None

    # ---------------------------------------------------------------- dialog
    def getStandardButtons(self):
        cancel = QtWidgets.QDialogButtonBox.Cancel
        try:
            return int(cancel)
        except TypeError:
            return cancel.value

    def reject(self):
        if self.done or not self._owns_dialog():
            return False
        self.done = True
        self._cleanup()
        if not self._owns_dialog():
            return False
        Gui.Control.closeDialog()
        # pkg432: Cancel / Esc before a plane was picked: a body made only for this sketch goes too
        try:
            body = self.body
            doc = body.Document if body is not None else None
            if doc is not None:
                doc_name, name = doc.Name, body.Name
                QtCore.QTimer.singleShot(0, lambda: _drop_after_cancel(doc_name, name, body))
        except Exception as _fw_err:
            _fw_log("sketchstart.py:reject-body", _fw_err)
        return True

    def accept(self):
        return self.reject()


_WAITS = {}              # document name -> (solidbody's count of changes, the answer)


def import_waits(doc):
    """A command that works on the part's body is live on an imported part too: the body is made when it starts.
    FreeCAD asks several times a second, so the answer is kept until something changes (400 solids: 40 ms a call)."""
    if doc is None:
        return False
    from . import solidbody
    solidbody.loose_solids(doc)             # it starts the watch for changes
    kept = _WAITS.get(doc.Name)
    if kept is None or kept[0] != solidbody._GEN[0] or not solidbody._OBSERVER:
        kept = _WAITS[doc.Name] = (solidbody._GEN[0], bool(_imported(doc)))
    return kept[1]


class BodyPicker(PlanePicker):
    """An imported file with several solids: which one the sketch or the feature goes on."""

    def __init__(self, doc, solids, native):
        self.solids = [(o.Name, o) for o in solids]
        title, icon = FEATURES.get(native) or _title_of(native)
        super().__init__(solids[0], title=title, icon=icon, planes=False, feature=native,
                         message=BODY_MESSAGE % len(solids))

    def picked(self):
        if self.done:
            return
        if not self._alive():
            self.done = True
            self._cleanup()
            return
        try:
            chosen = [entry.Object for entry in Gui.Selection.getSelectionEx()]
        except Exception:
            return
        if not chosen:
            return
        doc, native = self.body.Document, self.feature
        solid = next((o for name, o in self.solids if o is chosen[-1] and doc.getObject(name) is o), None)
        if solid is None:
            Gui.Selection.clearSelection()
            self.error.setText("That is not one of the solid bodies. Pick a solid body.")
            self.error.show()
            return

        def go_on():
            Gui.Selection.clearSelection()
            if _take(doc, solid) is None:
                return
            from . import featureflow
            if not featureflow.run(native):
                Gui.runCommand(native, 0)
        self._finish(go_on)


BODY_MESSAGE = "This part has %d solid bodies. Pick the one to work on."


def _title_of(native):
    if native != NATIVE and not is_draw_tool(native):
        try:
            from . import catalog
            entry = next(c for c in catalog._ALL if native in c.natives)
            return entry.label, entry.icon
        except Exception as error:
            _fw_log("sketchstart.py:title", error)
    return "Edit Sketch", "SKETCH_SKETCH"


class PlaneOverlay:
    """Front, Top and Right planes drawn and picked the SolidWorks way.

    The planes are Coin nodes that FreeCAD's own picking ignores; a click is
    tested against them here and against the model under the mouse, and the
    nearer one wins, so a face in front of a plane still gets picked.
    """

    def __init__(self, body, on_pick):
        self.body = body
        self.on_pick = on_pick
        self.view = view3d()
        if self.view is None:
            raise RuntimeError("no 3D view")
        from . import asmincontext
        self.frame = asmincontext.body_frame(body)      # in an assembly, where the component sits
        self.hover = None
        self.planes = []  # (name, origin feature, corners, normal axis, fill mat, edge mat)
        features = {}
        for obj in getattr(body.Origin, "OriginFeatures", []) or []:
            features[getattr(obj, "Role", obj.Name)] = obj
        self.root = coin.SoSeparator()
        style = coin.SoPickStyle()
        style.style = coin.SoPickStyle.UNPICKABLE
        self.root.addChild(style)
        light = coin.SoLightModel()
        light.model = coin.SoLightModel.BASE_COLOR
        self.root.addChild(light)
        hints = coin.SoShapeHints()
        hints.vertexOrdering = coin.SoShapeHints.COUNTERCLOCKWISE
        hints.shapeType = coin.SoShapeHints.UNKNOWN_SHAPE_TYPE
        self.root.addChild(hints)
        place = coin.SoTransform()
        place.translation.setValue(*self.frame.Base)
        place.rotation.setValue(*self.frame.Rotation.Q)
        self.root.addChild(place)
        lo, hi = self._extent()
        self.sw = _sw_details()
        self._span = max(h - l for l, h in zip(lo, hi))
        for name, role, (u, v) in DEFAULT_PLANES:
            feature = features.get(role)
            if feature is None:
                continue
            corners = []
            for a, b in ((lo[u], lo[v]), (hi[u], lo[v]), (hi[u], hi[v]), (lo[u], hi[v])):
                point = [0.0, 0.0, 0.0]
                point[u], point[v] = a, b
                corners.append(tuple(point))
            normal = 3 - u - v
            fill, edge = self._node(corners, name)
            self.planes.append((name, feature, corners, normal, (u, v), fill, edge))
        if self.sw and self.planes:
            self._cross_lines(lo, hi)
        self.view.getSceneGraph().addChild(self.root)
        self.callbacks = [
            (coin.SoMouseButtonEvent.getClassTypeId(), self._click),
            (coin.SoLocation2Event.getClassTypeId(), self._move),
        ]
        for kind, callback in self.callbacks:
            self.view.addEventCallbackPivy(kind, callback)

    # ------------------------------------------------------------ geometry
    def _extent(self):
        """Box the planes span: the part plus a margin, always around the origin."""
        lo, hi = [-25.0] * 3, [25.0] * 3
        try:
            shape = self.body.Shape.copy(False)
            shape.Placement = self.body.Placement.inverse().multiply(shape.Placement)
            box = shape.BoundBox
            if box.isValid() and box.DiagonalLength > 1e-6:
                margin = 0.12 * box.DiagonalLength
                lo = [min(box.XMin, 0.0) - margin, min(box.YMin, 0.0) - margin, min(box.ZMin, 0.0) - margin]
                hi = [max(box.XMax, 0.0) + margin, max(box.YMax, 0.0) + margin, max(box.ZMax, 0.0) + margin]
        except Exception as _fw_err:
            _fw_log("sketchstart.py:707", _fw_err)
        return lo, hi

    def _cross_lines(self, lo, hi):
        """sketchmsg2: dotted dark lines where the planes cross (the X, Y and Z axes within the planes)."""
        sep = coin.SoSeparator()
        mat = coin.SoMaterial()
        try:
            from . import style as _style
            cross = SW_CROSS_DARK if _style.dark() else SW_CROSS
        except Exception:
            cross = SW_CROSS
        mat.diffuseColor.setValue(*cross)
        sep.addChild(mat)
        draw = coin.SoDrawStyle()
        draw.lineWidth.setValue(1.0)
        draw.linePattern.setValue(0x3333)
        sep.addChild(draw)
        pts = []
        for k in range(3):
            a, b = [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]
            a[k], b[k] = lo[k], hi[k]
            pts += [tuple(a), tuple(b)]
        coords = coin.SoCoordinate3()
        coords.point.setValues(0, len(pts), pts)
        sep.addChild(coords)
        lines = coin.SoLineSet()
        lines.numVertices.setValues(0, 3, [2, 2, 2])
        sep.addChild(lines)
        self.root.addChild(sep)

    def _plane_label(self, corners, name):
        """sketchmsg2: the plane's name written in the plane, slanted, inside its top-left corner."""
        u_axis = [b - a for a, b in zip(corners[0], corners[1])]
        v_axis = [b - a for a, b in zip(corners[0], corners[3])]
        lu = sum(x * x for x in u_axis) ** 0.5 or 1.0
        lv = sum(x * x for x in v_axis) ** 0.5 or 1.0
        u_axis = [x / lu for x in u_axis]
        v_axis = [x / lv for x in v_axis]
        n_axis = [u_axis[1] * v_axis[2] - u_axis[2] * v_axis[1], u_axis[2] * v_axis[0] - u_axis[0] * v_axis[2],
                  u_axis[0] * v_axis[1] - u_axis[1] * v_axis[0]]
        size = 0.085 * self._span
        pad = 0.03 * self._span
        if name == "Top Plane":
            # FreeCAD's Z-up view puts Top's far edge right behind Front's top edge: its name goes in the near
            # corner so the two names never cross
            origin = [c + (u + v) * pad for c, u, v in zip(corners[0], u_axis, v_axis)]
        else:
            origin = [c + u * pad - v * (pad + size) for c, u, v in zip(corners[3], u_axis, v_axis)]
        slant = 0.25
        rows = (u_axis, [v + slant * u for v, u in zip(v_axis, u_axis)], n_axis, origin)
        label = coin.SoSeparator()
        mat = coin.SoMaterial()
        mat.diffuseColor.setValue(*SW_PLANE_TEXT)
        label.addChild(mat)
        xf = coin.SoMatrixTransform()
        xf.matrix.setValue(coin.SbMatrix(rows[0][0], rows[0][1], rows[0][2], 0,
                                         rows[1][0], rows[1][1], rows[1][2], 0,
                                         rows[2][0], rows[2][1], rows[2][2], 0,
                                         rows[3][0], rows[3][1], rows[3][2], 1))
        label.addChild(xf)
        font = coin.SoFont()
        font.name.setValue("Sans:Bold")
        font.size.setValue(size)
        label.addChild(font)
        text = coin.SoAsciiText()
        text.string.setValue(name)
        label.addChild(text)
        return label

    def _node(self, corners, name=""):
        sep = coin.SoSeparator()
        fill = coin.SoMaterial()
        fill.diffuseColor.setValue(*PLANE_FILL)
        fill.transparency.setValue(1.0 if self.sw else 0.78)
        sep.addChild(fill)
        coords = coin.SoCoordinate3()
        coords.point.setValues(0, 4, corners)
        sep.addChild(coords)
        face = coin.SoFaceSet()
        face.numVertices.setValue(4)
        sep.addChild(face)
        edge = coin.SoMaterial()
        edge.diffuseColor.setValue(*(SW_PLANE_EDGE if self.sw else PLANE_EDGE))
        sep.addChild(edge)
        draw = coin.SoDrawStyle()
        draw.lineWidth.setValue(1.5)
        sep.addChild(draw)
        outline = coin.SoCoordinate3()
        outline.point.setValues(0, 5, corners + [corners[0]])
        sep.addChild(outline)
        line = coin.SoLineSet()
        line.numVertices.setValue(5)
        sep.addChild(line)
        if name and self.sw:
            sep.addChild(self._plane_label(corners, name))
        elif name:
            # SolidWorks writes each plane's name by its corner ("Front Plane", "Top Plane", "Right Plane")
            label = coin.SoSeparator()
            move = coin.SoTranslation()
            move.translation.setValue(*corners[3])
            label.addChild(move)
            font = coin.SoFont()
            font.size.setValue(14)
            label.addChild(font)
            text = coin.SoText2()
            text.string.setValue("  " + name)
            label.addChild(text)
            sep.addChild(label)
        self.root.addChild(sep)
        return fill, edge

    def _ray(self, pos):
        """(origin, direction) of the line of sight under a view position."""
        point = self.view.getPoint(pos[0], pos[1])
        if self.view.getCameraType() == "Perspective":
            cam = self.view.getCameraNode().position.getValue().getValue()
            start = App.Vector(*cam)
            direction = point - start
        else:
            direction = self.view.getViewDirection()
            start = point - direction * 1e6
        if direction.Length < 1e-12:
            return None
        direction.normalize()
        return start, direction

    def _plane_at(self, pos):
        """(distance, plane) of the nearest default plane under the mouse."""
        ray = self._ray(pos)
        if ray is None:
            return None
        back = self.frame.inverse()
        start, direction = back.multVec(ray[0]), back.Rotation.multVec(ray[1])
        best = None
        for plane in self.planes:
            corners, n, (u, v) = plane[2], plane[3], plane[4]
            if abs(direction[n]) < 1e-9:
                continue
            t = -start[n] / direction[n]
            if t <= 0:
                continue
            hit = start + direction * t
            if not (corners[0][u] <= hit[u] <= corners[2][u] and corners[0][v] <= hit[v] <= corners[2][v]):
                continue
            if best is None or t < best[0]:
                best = (t, plane, start)
        return best

    def _model_under(self, pos):
        """True when the part is under the mouse (FreeCAD's own ray pick).

        The planes are unpickable, so a hit here is the part itself; a face
        the mouse is on wins over any plane, in front or behind.
        """
        try:
            viewer = self.view.getViewer()
            region = viewer.getSoRenderManager().getViewportRegion()
            action = coin.SoRayPickAction(region)
            action.setPoint(coin.SbVec2s(int(pos[0]), int(pos[1])))
            action.setRadius(2)
            action.apply(viewer.getSceneGraph())
            if action.getPickedPoint() is not None:
                return True
        except Exception as _fw_err:
            _fw_log("sketchstart.py:802", _fw_err)
        try:
            info = self.view.getObjectInfo((pos[0], pos[1]))
        except Exception:
            info = None
        return bool(info and "x" in info)

    def _target(self, pos):
        """The plane under the mouse, unless the part is there."""
        if self._model_under(pos):
            return None
        found = self._plane_at(pos)
        return found[1] if found is not None else None

    # ------------------------------------------------------------ events
    def _set_hover(self, plane):
        if plane is self.hover:
            return
        for item in self.planes:
            lit = item is plane
            if self.sw:     # sketchmsg2 (shot 30b): an orange outline, no fill
                item[6].diffuseColor.setValue(*(SW_HOVER_EDGE if lit else SW_PLANE_EDGE))
                continue
            item[5].diffuseColor.setValue(*(HOVER_FILL if lit else PLANE_FILL))
            item[5].transparency.setValue(0.70 if lit else 0.78)
            item[6].diffuseColor.setValue(*(HOVER_EDGE if lit else PLANE_EDGE))
        self.hover = plane
        if plane is not None:
            QtWidgets.QToolTip.showText(QtGui.QCursor.pos(), plane[0])
        else:
            QtWidgets.QToolTip.hideText()

    def _move(self, node):
        try:
            self._set_hover(self._target(node.getEvent().getPosition().getValue()))
        except Exception as _fw_err:
            _fw_log("sketchstart.py:835", _fw_err)

    def _click(self, node):
        event = node.getEvent()
        if not coin.SoMouseButtonEvent.isButtonPressEvent(event, coin.SoMouseButtonEvent.BUTTON1):
            return
        try:
            plane = self._target(event.getPosition().getValue())
        except Exception:
            plane = None
        if plane is None:
            return  # The model is under the mouse: FreeCAD selects the face.
        node.setHandled()
        QtCore.QTimer.singleShot(0, lambda: self.on_pick(plane[1]))

    def remove(self):
        for kind, callback in self.callbacks:
            try:
                self.view.removeEventCallbackPivy(kind, callback)
            except Exception as _fw_err:
                _fw_log("sketchstart.py:855", _fw_err)
        self.callbacks = []
        try:
            from . import scenedetach; scenedetach.detach_later(self.view.getSceneGraph(), self.root)
        except Exception as _fw_err:
            _fw_log("sketchstart.py:860", _fw_err)
        QtWidgets.QToolTip.hideText()
