# SPDX-License-Identifier: LGPL-2.1-or-later
"""partdrop-050: drag a part from its window into an assembly window to insert it.

SolidWorks, a part window and an assembly window tiled: dragging the part's name (the top row of
its FeatureManager tree) into the assembly window inserts the part as a component where it is
dropped (the first component of an assembly is fixed, as with Insert Components).

FreeWorks: the top row of the FeatureManager tree could not be dragged (only features moved, for
reordering) and a 3D view took no drops of parts, so the part had to be inserted through Insert
Components.

With this on:
  * the part row of a part's tree can be dragged;
  * over an assembly's window, that window becomes active and the pointer says "Insert Part1";
  * the drop inserts the part as a component (asmcore.insert, as Insert Components does) with its
    middle where the pointer is: on the assembly's geometry under the pointer, else on the plane
    through the assembly origin facing the screen. One undo step "Insert Component". The fix mode
    of Insert Components applies (the first component fixed).
FreeCAD keeps components as links to saved files: a part never saved is not inserted, the status
bar says to save it first (Insert Components asks the same in a box). An unsaved assembly is held
in its holding file, as Insert Components does.

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/PartDragIntoAssembly (bool; read at start-up).
fmtree.py is not edited: Model.flags and Model.mimeData are wrapped at start-up, and one application
event filter watches drops of a part on 3D views.
"""
import FreeCAD as App

PARAM = "PartDragIntoAssembly"
MIME = "application/x-freeworks-part"       # the document name of the dragged part
ORIGINAL = {}
STATE = {"filter": None, "view": None}


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


# --------------------------------------------------------------------------- plain logic
def is_part(doc):
    try:
        objs = doc.Objects
    except Exception:
        return False
    if any(o.TypeId in ("Assembly::AssemblyObject", "TechDraw::DrawPage") for o in objs):
        return False
    return any(o.TypeId in ("PartDesign::Body", "Part::Feature") or o.TypeId.startswith("Part::") for o in objs)


def why_not(part_doc, asm_doc):
    """None when part_doc can go into asm_doc, else what the status bar says."""
    if part_doc is None or asm_doc is None:
        return "Drop a part on an assembly"
    if part_doc is asm_doc:
        return "The part is this document"
    if not is_part(part_doc):
        return "%s is not a part" % part_doc.Label
    if not getattr(part_doc, "FileName", ""):
        return "Save %s first: the assembly keeps its components as links to their saved files" % part_doc.Label
    return None


def middle_at(point, box_centre):
    """The component's placement base so the middle of its box is at point."""
    return App.Vector(point) - App.Vector(box_centre)


# --------------------------------------------------------------------------- the tree side
def flags(self, index):
    f = ORIGINAL["flags"](self, index)
    try:
        from PySide import QtCore
        node = self.node(index)
        if node is not None and node is getattr(self, "part", None) and is_part(getattr(self, "doc", None)):
            f |= QtCore.Qt.ItemIsDragEnabled
    except Exception:
        pass
    return f


def mimeData(self, indexes):
    data = ORIGINAL["mimeData"](self, indexes)
    try:
        doc = getattr(self, "doc", None)
        part = getattr(self, "part", None)
        if doc is not None and part is not None and any(self.node(i) is part for i in indexes):
            from PySide import QtCore
            data.setData(MIME, QtCore.QByteArray(doc.Name.encode()))
            arm()
    except Exception:
        pass
    return data


# --------------------------------------------------------------------------- the assembly window side
def _dragged(mime):
    try:
        if not mime.hasFormat(MIME):
            return None
        return App.listDocuments().get(bytes(mime.data(MIME)).decode())
    except Exception:
        return None


def _assembly(doc):
    try:
        from . import asmcore as ac
        return ac.assembly_of(doc)
    except Exception:
        return None


def drop_point(view, xy):
    """Where the pointer is in the assembly: on its geometry under it, else on the plane through the origin
    facing the screen."""
    try:
        info = view.getObjectInfo(xy)
        if info and info.get("x") is not None:
            return App.Vector(info["x"], info["y"], info["z"])
    except Exception:
        pass
    try:
        p = App.Vector(view.getPoint(xy[0], xy[1]))
        d = App.Vector(view.getViewDirection())
        if d.Length > 1e-12:
            d.normalize()
            return p - d * p.dot(d)
        return p
    except Exception:
        return App.Vector()


def insert(asm, part_doc, point):
    """The part as a component of asm with its middle at point; returns it (one undo step)."""
    from . import asmcore as ac
    target = ac.part_object(part_doc)
    if target is None:
        raise RuntimeError("%s has no part to insert" % part_doc.Label)
    doc = asm.Document
    if not doc.FileName:
        try:
            from . import asmpm
            asmpm.hold(doc)
        except Exception:
            pass
    doc.openTransaction("Insert Component")
    try:
        comp = ac.insert(asm, target, App.Placement())
        doc.recompute()
        box = comp.Shape.BoundBox if comp.Shape.BoundBox.isValid() else None
        centre = box.Center if box is not None else App.Vector()
        comp.Placement = App.Placement(middle_at(point, centre), App.Rotation())
        try:
            from . import asmpm
            asmpm.apply_fix_mode(asm, comp, asmpm.fix_mode())
            asmpm._tree_rows_again()
        except Exception:
            pass
        doc.recompute()
        doc.commitTransaction()
        return comp
    except Exception:
        doc.abortTransaction()
        raise


def _says(text):
    try:
        import FreeCADGui as Gui
        Gui.getMainWindow().statusBar().showMessage(text, 5000)
    except Exception:
        pass


def _make_filter():
    from PySide import QtCore
    E = QtCore.QEvent

    class _PartDrop(QtCore.QObject):
        def eventFilter(self, obj, event):
            t = event.type()
            if t not in (E.DragEnter, E.DragMove, E.Drop):
                return False
            try:
                part_doc = _dragged(event.mimeData())
                if part_doc is None or not enabled():
                    return False
                from . import treedrag as td
                viewer = td._graphics(obj)
                if viewer is None:
                    return False
                if t == E.DragEnter:
                    view = td._view_for(obj, part_doc)   # makes the window under the pointer active
                    import FreeCADGui as Gui
                    gdoc = Gui.ActiveDocument
                    asm = _assembly(gdoc.Document) if gdoc is not None else None
                    STATE["view"] = (gdoc.ActiveView, asm) if asm is not None else None
                    del view
                if STATE["view"] is None:
                    return False
                view, asm = STATE["view"]
                why = why_not(part_doc, asm.Document)
                if t == E.DragMove or t == E.DragEnter:
                    td._tag(why or "Insert %s" % part_doc.Label)
                    if why:
                        event.ignore()
                    else:
                        event.setDropAction(QtCore.Qt.MoveAction)     # the tree offers Move only; nothing
                        event.accept()                                # leaves the part's tree
                    return True
                td._tag("")
                STATE["view"] = None
                if why:
                    _says(why)
                    event.ignore()
                    return True
                event.setDropAction(QtCore.Qt.MoveAction)
                event.accept()
                point = drop_point(view, td.coin_point(viewer, obj, td._pos(event)))
                comp = insert(asm, part_doc, point)
                from . import asmcore as ac
                _says(ac.left_out_message(comp.LinkedObject) or "Inserted %s" % comp.Label)
                return True
            except Exception as err:
                _says("The part was not inserted: %s" % err)
                return False

    return _PartDrop


def arm():
    """A part row drag is starting: watch drops on 3D views (once)."""
    if STATE["filter"] is not None or not enabled():
        return
    try:
        from PySide import QtWidgets
        app = QtWidgets.QApplication.instance()
        STATE["filter"] = _make_filter()(app)
        app.installEventFilter(STATE["filter"])
    except Exception:
        STATE["filter"] = None


def install():
    """Wrap fmtree.Model.flags / mimeData; True when on."""
    if not enabled():
        return False
    from . import fmtree
    cls = fmtree.Model
    for name, fn in (("flags", flags), ("mimeData", mimeData)):
        if getattr(cls, name) is not fn:
            ORIGINAL.setdefault(name, getattr(cls, name))
            setattr(cls, name, fn)
    return True
