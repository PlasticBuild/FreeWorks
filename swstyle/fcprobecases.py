# SPDX-License-Identifier: LGPL-2.1-or-later
"""The cases fcprobe.py tries in a separate, hidden FreeCAD: is a fault of FreeCAD that we work around still there?

This file is run by that FreeCAD, never imported by the add-on. FW_PROBE: the case. FW_PROBE_OUT: the file for the answer:
"start", then "gone" or "there". Nothing after "start" means that FreeCAD closed. Everything is made in new documents and in the
folder of FW_PROBE_OUT. A case ends FreeCAD itself. asmundo, exprlinks and straystep find their fault too, but cover only a part
of what our module for it does, so fcprobe.py does not go by them yet."""
import os
import sys
import time

import FreeCAD as App

FOLDER = os.path.dirname(os.environ["FW_PROBE_OUT"])
V = App.Vector
SHEET = os.environ.get("FW_PROBE_SHEET", "")     # a drawing sheet of ours: FreeCAD moves its own about


def say(word):
    with open(os.environ["FW_PROBE_OUT"], "a") as f:
        f.write(word + "\n")
        f.flush()
        os.fsync(f.fileno())


def spin(seconds):
    from PySide import QtCore
    end = time.time() + seconds
    while time.time() < end:
        QtCore.QCoreApplication.processEvents()
        time.sleep(0.005)


def saved(name):
    doc = App.newDocument(name)
    doc.UndoMode = 1
    doc.saveAs(os.path.join(FOLDER, name + ".FCStd"))
    return doc


# ---- cases that end FreeCAD while the fault is there. True: it is gone ------------------------------------

def window():
    """No fault: a hidden FreeCAD can do all that the window cases need. When this one fails, their answers count for nothing."""
    import FreeCADGui as Gui
    doc = App.newDocument("Plain")
    doc.UndoMode = 1
    spin(.3)
    doc.openTransaction("make")
    doc.addObject("Part::Box", "B")
    doc.commitTransaction()
    doc.recompute()
    Gui.runCommand("Std_Undo", 0)
    spin(.1)
    undone = not doc.Objects
    Gui.runCommand("Std_Redo", 0)
    spin(.1)
    done = len(doc.Objects) == 1
    a = doc.addObject("Assembly::AssemblyObject", "Assembly")
    doc.recompute()
    edit = Gui.ActiveDocument.setEdit(a.Name)
    spin(.1)
    Gui.ActiveDocument.resetEdit()
    spin(.1)
    App.closeDocument(doc.Name)
    for name in ("PartDesignWorkbench", "AssemblyWorkbench"):
        Gui.activateWorkbench(name)
        spin(.1)
    return undone and done and edit is not False


def redo():
    import FreeCADGui as Gui
    doc = App.newDocument("Redo")
    doc.UndoMode = 1
    spin(.3)
    for _ in range(12):
        doc.openTransaction("make")
        names = [doc.addObject("Part::Box", "B").Name for _ in range(5)]
        doc.recompute()
        doc.commitTransaction()
        spin(.05)
        doc.openTransaction("delete")
        for name in names:
            doc.removeObject(name)
        doc.commitTransaction()
        spin(.05)
        for _ in range(2):
            Gui.runCommand("Std_Undo", 0)
            spin(.05)
        doc.openTransaction("other")
        doc.addObject("App::DocumentObjectGroup", "G")
        doc.commitTransaction()
        spin(.05)
        Gui.runCommand("Std_Undo", 0)
        spin(.05)
        Gui.runCommand("Std_Redo", 0)
        spin(.05)
    return True


def leftcall():
    import FreeCADGui as Gui
    for _ in range(12):
        doc = App.newDocument("Asm")
        a = doc.addObject("Assembly::AssemblyObject", "Assembly")
        doc.recompute()
        spin(.06)
        for _ in range(2):
            Gui.ActiveDocument.setEdit(a.Name)
            spin(.06)
            Gui.ActiveDocument.resetEdit()
            spin(.06)
        App.closeDocument(doc.Name)
        spin(.06)
        for name in ("PartDesignWorkbench", "AssemblyWorkbench"):
            Gui.activateWorkbench(name)
            spin(.06)
        other = App.newDocument("Other")
        for i in range(40):
            other.addObject("App::DocumentObjectGroup", "g%d" % i)
        App.closeDocument(other.Name)
    return True


def closelinks():
    for n in range(1, 13):
        part, sheet = saved("P%d" % n), saved("D%d" % n)
        box = part.addObject("Part::Box", "Box")
        part.recompute()
        part.save()
        keep = []
        for _ in range(3):
            k = sheet.addObject("App::FeaturePython", "Keep")
            k.addProperty("App::PropertyXLinkList", "X")
            k.X = [box]
            keep.append(k)
        sheet.clearUndos()
        keep[n % 3].removeProperty("X")
        App.closeDocument(part.Name)
        App.closeDocument(sheet.Name)
    return True


def previewlock():
    """The preview of an open Pocket is due while the part rebuilds. Where that stands still for good, faulthandler ends FreeCAD."""
    import faulthandler
    import FreeCADGui as Gui
    import Part
    doc = App.newDocument("Lock")
    body = doc.addObject("PartDesign::Body", "Body")
    box = body.newObject("PartDesign::AdditiveBox", "Box")
    box.Length, box.Width, box.Height = 100, 60, 30
    sketch = body.newObject("Sketcher::SketchObject", "Sketch")
    sketch.Placement.Base = V(0, 0, 30)
    sketch.addGeometry(Part.Circle(V(30, 30, 0), V(0, 0, 1), 8), False)
    doc.recompute()
    pocket = body.newObject("PartDesign::Pocket", "Pocket")
    pocket.Profile, pocket.Length = sketch, 5
    first = [doc.addObject("App::FeaturePython", "First") for _ in range(4)]
    for one in first:
        one.Proxy = _Slow()
    pocket.addProperty("App::PropertyLinkList", "Before")       # without it FreeCAD's order is another one each time
    pocket.Before = first
    doc.recompute()
    nothing = open(os.devnull, "w")
    faulthandler.dump_traceback_later(25, exit=True, file=nothing)
    for depth in (6, 9, 4):
        Gui.ActiveDocument.setEdit(pocket.Name)
        spin(.3)
        pocket.Length = depth
        for one in first:
            one.touch()
        doc.recompute()
        spin(.2)
        Gui.ActiveDocument.resetEdit()
        spin(.1)
    faulthandler.cancel_dump_traceback_later()
    return abs(box.Shape.Volume - pocket.Shape.Volume - 3.14159265 * 64 * 4) < .1


class _Slow:
    """Takes a moment to rebuild: FreeCAD turns the event loop at most every 0.1 s."""
    def execute(self, obj):
        time.sleep(.12)


def _page(doc, shapes):
    page = doc.addObject("TechDraw::DrawPage", "Page")
    sheet = doc.addObject("TechDraw::DrawSVGTemplate", "Sheet")
    sheet.Template = SHEET
    page.Template = sheet
    view = doc.addObject("TechDraw::DrawViewPart", "View")
    page.addView(view)
    view.Source = shapes
    view.Direction, view.XDirection = V(0, 0, 1), V(1, 0, 0)
    doc.recompute()
    return page, view


def _plate(doc, holes):
    box = doc.addObject("Part::Box", "Plate")
    box.Length, box.Width, box.Height = 100, 60, 15
    tools = []
    for i in range(holes):
        c = doc.addObject("Part::Cylinder", "C")
        c.Radius, c.Height, c.Placement.Base = 2, 40, V(5 + 9 * (i % 11), 5 + 9 * (i // 11), -5)
        tools.append(c)
    many = doc.addObject("Part::Compound", "Tools")
    many.Links = tools
    cut = doc.addObject("Part::Cut", "Cut")
    cut.Base, cut.Tool = box, many
    doc.recompute()
    return box, cut


def cosmetic():
    doc = App.newDocument("Cosmetic")
    doc.UndoMode = 1
    _box, cut = _plate(doc, 1)
    _p, view = _page(doc, [cut])
    for _ in range(100):                # FreeCAD works the view's lines out in the background
        spin(.1)
        if view.getVisibleEdges():
            break
    spin(.5)
    line = view.makeCosmeticLine(V(0, 0, 0), V(20, 0, 0))
    makers = ((lambda i: view.makeCosmeticLine(V(0, i, 0), V(20, i, 0)), view.removeCosmeticEdge, "CosmeticEdges"),
              (lambda i: view.makeCosmeticVertex(V(3 + i, 5, 0)), view.removeCosmeticVertex, "CosmeticVertexes"),
              (lambda i: view.makeCenterLine(["Face0"], i % 2), view.removeCenterLine, "CenterLines"))
    kind = os.environ.get("FW_PROBE_KIND", "")      # for tests: one kind alone
    for make, remove, prop in makers:
        if kind and kind != prop:
            continue
        for i in range(4):
            doc.openTransaction("make")
            tag = make(i)
            doc.commitTransaction()
            count = len(getattr(view, prop))
            for end in (lambda: (doc.commitTransaction(), doc.undo()), doc.abortTransaction):    # Undo, then Cancel
                doc.openTransaction("remove")
                remove(tag)
                end()
                doc.recompute()
                spin(.1)
                if len(getattr(view, prop)) != count:
                    return False
    return bool(line)


def asmundo():
    import FreeCADGui as Gui
    part = saved("Part")
    box = part.addObject("Part::Box", "Box")
    part.recompute()
    inner = box
    for name in ("Sub", "Mid"):             # a part in Sub in Mid
        doc = saved(name)
        a = doc.addObject("Assembly::AssemblyObject", "Assembly")
        for i in range(2):
            link = a.newObject("Assembly::AssemblyLink" if inner is not box else "App::Link", "L%d" % i)
            link.LinkedObject = inner
        doc.recompute()
        doc.save()
        inner = a
    top = saved("Top")
    a = top.addObject("Assembly::AssemblyObject", "Assembly")
    top.recompute()
    spin(.3)
    for _ in range(3):
        top.openTransaction("insert")
        a.newObject("Assembly::AssemblyLink", "New").LinkedObject = inner
        top.recompute()
        top.commitTransaction()
        spin(.2)
        for name in ("Std_Undo", "Std_Redo", "Std_Undo", "Std_Redo"):
            Gui.runCommand(name, 0)
            spin(.2)
            top.recompute()
    return True


# ---- cases with a wrong result while the fault is there ---------------------------------------------------

def exprlinks():
    doc = App.newDocument("Expr")
    doc.UndoMode = 1
    one = doc.addObject("Part::Box", "One")
    doc.addObject("Part::Box", "Two").setExpression("Length", "One.Length * 2")
    doc.recompute()
    doc.openTransaction("delete")
    doc.removeObject("Two")
    doc.commitTransaction()
    doc.undo()
    doc.recompute()
    one.Length = 7
    doc.recompute()
    return abs(doc.getObject("Two").Length.Value - 14) < 1e-9


def unitkeep():
    inch, mm = App.newDocument("Inch"), App.newDocument("Mm")
    names = inch.getEnumerationsOfProperty("UnitSystem")
    inch.UnitSystem, mm.UnitSystem = names[3], names[0]
    App.setActiveDocument(inch.Name)
    spin(.2)
    if inch.UnitSystem != names[3]:
        raise RuntimeError("the units did not hold before the test")
    mm.Comment = "saved"
    spin(.2)
    kept = inch.UnitSystem == names[3]
    inch.UnitSystem = names[3]
    spin(.2)
    mm.addObject("Part::Box", "B").setEditorMode("Length", 1)
    spin(.2)
    return kept and inch.UnitSystem == names[3]


def straystep():
    doc = App.newDocument("Stray")
    doc.UndoMode = 1
    doc.openTransaction("a")
    name = doc.addObject("Part::Box", "X").Name
    doc.commitTransaction()
    doc.removeObject(name)
    return not doc.HasPendingTransaction


# ---- what our code takes for granted (fcprobe.BASIS). True: this FreeCAD does it another way ---------------------

def _lines(view):
    """The view's lines, once FreeCAD has worked them out in the background."""
    for _ in range(100):
        spin(.1)
        if view.getVisibleEdges():
            spin(.3)
            return view.getVisibleEdges()
    raise RuntimeError("no lines")


def _near(got, wanted):
    say("measured " + " ".join("%.3f" % x for x in got))
    return len(got) == len(wanted) and all(abs(a - b) < .02 for a, b in zip(got, wanted))


def sectionplace():
    """A section view is drawn around its SectionOrigin."""
    doc = App.newDocument("Section")
    box = doc.addObject("Part::Box", "Box")
    box.Length, box.Width, box.Height = 100, 40, 20
    page, view = _page(doc, [box])
    _lines(view)
    cut = doc.addObject("TechDraw::DrawViewSection", "Section")
    page.addView(cut)
    cut.BaseView, cut.Source, cut.SectionSymbol = view, [box], "A"
    cut.SectionNormal = cut.Direction = V(0, -1, 0)
    cut.XDirection, cut.SectionOrigin = V(1, 0, 0), V(20, 20, 5)
    cut.ScaleType, cut.Scale = 2, 1
    doc.recompute()
    around = App.BoundBox()
    for edge in _lines(cut):
        around.add(edge.BoundBox)
    return not _near([around.XMin, around.XMax, min(abs(around.YMin), abs(around.YMax))], [-20, 80, 5])


def detailplace():
    """A detail view is drawn around its AnchorPoint. When its parent view is turned, it is off by the distance between the middles of two boxes."""
    import Part
    doc = App.newDocument("Detail")
    outline = [V(0, 0, 0), V(100, 0, 0), V(100, 20, 0), V(30, 20, 0), V(30, 70, 0), V(0, 70, 0), V(0, 0, 0)]
    solid = Part.Face(Part.makePolygon(outline)).extrude(V(0, 0, 10)).cut(Part.makeCylinder(3, 30, V(80, 10, -5)))
    part = doc.addObject("Part::Feature", "Part")
    part.Shape = solid
    got = []
    for turn, x, y in (0, 30, -25), (30, 38.4808, -6.6506):       # where the hole is on the parent view, from its middle
        page, view = _page(doc, [part])
        view.ScaleType, view.Scale, view.Rotation = 2, 1, turn
        doc.recompute()
        _lines(view)
        detail = doc.addObject("TechDraw::DrawViewDetail", "Detail")
        page.addView(detail)
        detail.BaseView, detail.Source, detail.Direction, detail.XDirection = view, [part], view.Direction, view.XDirection
        detail.AnchorPoint, detail.Radius = V(x, y, 0), 25
        detail.ScaleType, detail.Scale = 2, 1
        doc.recompute()
        rings = [e.Curve.Center for e in _lines(detail) if type(e.Curve).__name__ == "Circle" and abs(e.Curve.Radius - 3) < .01]
        got += [rings[0].x, rings[0].y] if rings else [999, 999]
    return not _near(got, DETAIL)


DETAIL = [0, 0, 0, -17.5]          # the hole's middle in the detail: straight parent view, turned one (drawdetailcircle.off works the 17.5 out)


def _outline(body, name, x, y, w, h):
    import Part
    sketch = body.newObject("Sketcher::SketchObject", name)
    sketch.AttachmentSupport, sketch.MapMode = [(body.Origin.OriginFeatures[3], "")], "FlatFace"
    at = [V(x, y, 0), V(x + w, y, 0), V(x + w, y + h, 0), V(x, y + h, 0)]
    for i in range(4):
        sketch.addGeometry(Part.LineSegment(at[i], at[(i + 1) % 4]), False)
    return sketch


def faceoffset():
    """An Offset from a face goes past the face, and stops short of it where the middle of the outline lies beside the face."""
    ends = []
    for x in (0, 60):
        doc = App.newDocument("Offset")
        body = doc.addObject("PartDesign::Body", "Body")
        sketch = _outline(body, "Outline", x, 0, 20, 20)
        wall = body.newObject("PartDesign::AdditiveBox", "Wall")
        wall.Length, wall.Width, wall.Height = 30, 30, 5
        wall.Placement.Base = V(0, 0, 40)
        doc.recompute()
        face = [i + 1 for i, f in enumerate(wall.Shape.Faces) if abs(f.CenterOfMass.z - 40) < 1e-6][0]
        pad = body.newObject("PartDesign::Pad", "Pad")
        pad.Profile, pad.Type, pad.UpToFace, pad.Offset = sketch, "UpToFace", (wall, ["Face%d" % face]), 3
        doc.recompute()
        ends.append(pad.AddSubShape.BoundBox.ZMax + pad.Placement.Base.z)
    return not _near(ends, [43, 37])


def copynumbers():
    """A linear pattern in two directions numbers its copies along Direction 2 first."""
    import re
    doc = App.newDocument("Pattern")
    body = doc.addObject("PartDesign::Body", "Body")
    sketch = _outline(body, "Outline", 0, 0, 5, 5)
    pad = body.newObject("PartDesign::Pad", "Pad")
    pad.Profile, pad.Length = sketch, 5
    rows = body.newObject("PartDesign::LinearPattern", "Rows")
    rows.Originals = [pad]
    rows.Direction, rows.Length, rows.Occurrences = (body.Origin.OriginFeatures[0], [""]), 40, 3
    rows.Direction2, rows.Length2, rows.Occurrences2 = (body.Origin.OriginFeatures[1], [""]), 20, 2
    body.Tip = rows
    doc.recompute()
    where = {}
    for i, face in enumerate(rows.Shape.Faces):
        name = rows.Shape.getElementMappedName("Face%d" % (i + 1))
        number = re.findall(r";_(\d+)", str(name[0] if isinstance(name, tuple) else name))
        if number:
            where.setdefault(int(number[-1]), set()).add((round(face.CenterOfMass.x // 20), round(face.CenterOfMass.y // 20)))
    if not where:
        raise RuntimeError("no names")
    say("measured %s" % "".join(str(sorted(where.items())).split()))
    return where != {2: {(1, 0)}, 3: {(1, 1)}, 4: {(2, 0)}, 5: {(2, 1)}}


def quiet():
    """A fault that closes FreeCAD ends this hidden one without a trace: no crash for the system to see, so no dump, no error window,
    no entry in the system's log. FreeCAD's own handlers (they write a crash.dmp) are replaced by the C library's _exit."""
    import ctypes
    import signal
    pointer = ctypes.c_void_p
    if os.name == "nt":
        library, kernel = ctypes.cdll.ucrtbase, ctypes.windll.kernel32
        end = ctypes.cast(library._exit, pointer)
        kernel.SetUnhandledExceptionFilter.argtypes, kernel.SetUnhandledExceptionFilter.restype = [pointer], pointer
        kernel.SetUnhandledExceptionFilter(end)
        library._set_abort_behavior(0, 3)       # abort() shows and reports nothing
        kinds = (signal.SIGABRT,)
    else:
        import resource
        library = ctypes.CDLL(None)
        end = ctypes.cast(library._exit, pointer)
        os.nice(15)                             # last in line for the processor
        signal.signal(signal.SIGALRM, signal.SIG_DFL)
        signal.alarm(int(os.environ.get("FW_PROBE_END", 120)))  # ends itself, frozen too, when nobody is left to end it
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        kinds = (signal.SIGSEGV, signal.SIGABRT, signal.SIGBUS, signal.SIGFPE, signal.SIGILL)
    library.signal.argtypes, library.signal.restype = [ctypes.c_int, pointer], pointer
    for kind in kinds:
        library.signal(int(kind), end)


def main():
    case = os.environ["FW_PROBE"]
    quiet()
    say("start")
    if "swstyle" in sys.modules:        # with our own changes on it says nothing about FreeCAD
        say("unknown")
    else:
        try:
            say("gone" if globals()[case]() else "there")
        except Exception as error:
            say("unknown %s: %s" % (type(error).__name__, error))
    os._exit(0)


if App.GuiUp:
    from PySide import QtCore
    QtCore.QTimer.singleShot(3000, main)
else:
    main()
