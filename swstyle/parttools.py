# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks part commands with no FreeCAD button: Invert Selection (right-click), Delete Hole and
Radiate Surface (Insert > Surface), Save Bodies (Insert > Features) and Add Comment (right-click >
Comment).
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

import os

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtWidgets

from .widgets import ui_font


# ------------------------------------------------------------------ Invert Selection
def _kind(sub):
    for k in ("Face", "Edge", "Vertex"):
        if sub.startswith(k):
            return k
    return ""


def inverted_selection():
    """[(object, sub)] that Invert Selection picks: the other faces (edges, vertices) of the same
    objects when elements are picked; the other visible objects when whole objects are."""
    sel = Gui.Selection.getSelectionEx()
    out = []
    whole = [s.Object for s in sel if not s.SubElementNames]
    for s in sel:
        if not s.SubElementNames:
            continue
        kinds = {_kind(n) for n in s.SubElementNames} - {""}
        picked = set(s.SubElementNames)
        shape = s.Object.Shape
        for kind in kinds:
            count = len({"Face": shape.Faces, "Edge": shape.Edges, "Vertex": shape.Vertexes}[kind])
            for i in range(1, count + 1):
                name = "%s%d" % (kind, i)
                if name not in picked:
                    out.append((s.Object, name))
    if whole:
        from .evaluate import visible_bodies
        for obj in visible_bodies(whole[0].Document):
            if obj not in whole:
                out.append((obj, ""))
    return out


def invert_selection():
    picks = inverted_selection()
    if not picks and not Gui.Selection.getSelectionEx():
        return
    Gui.Selection.clearSelection()
    for obj, sub in picks:
        Gui.Selection.addSelection(obj.Document.Name, obj.Name, sub)


# ------------------------------------------------------------------ Delete Hole
class DeleteHole:
    """SolidWorks' Delete Hole: the surface body with the picked holes filled. A picked hole edge fills that
    hole only; a picked face fills all of its holes. The rest of the surface body stays."""

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyLinkSubList", "Faces", "Delete Hole", "Hole edges, or faces whose holes are removed")

    def execute(self, obj):
        import Part
        out = []
        for link, subs in obj.Faces:
            shape = link.Shape
            whole, loops = set(), []
            for sub in subs:
                name = sub.split(".")[-1].lstrip("?")
                if name.startswith("Face"):
                    whole.add(int(name[4:]) - 1)
                elif name.startswith("Edge"):
                    loops.append(shape.getElement(name))
            out += filled_body(shape, whole, loops)
        if not out:
            obj.Shape = Part.Shape()
            return
        obj.Shape = out[0] if len(out) == 1 else Part.Compound(out)

    def dumps(self):
        return None

    def loads(self, state):
        return None


def filled_body(shape, whole=(), edges=()):
    """[the surface body with holes filled]: every inner loop of the faces whole (indexes), and the inner
    loops holding one of edges."""
    import Part
    faces, changed = [], False
    for i, face in enumerate(shape.Faces):
        outer = face.OuterWire
        inner = [w for w in face.Wires if not w.isSame(outer)]
        keep = [] if i in whole else [w for w in inner if not any(any(e.isSame(x) for x in w.Edges) for e in edges)]
        if len(keep) != len(inner):
            new = Part.Face(face.Surface, [outer] + keep) if keep else fill_holes(face)
            try:
                new.validate()
            except Exception as _fw_err:
                _fw_log("parttools.py:118", _fw_err)
            faces.append(new)
            changed = True
        else:
            faces.append(face)
    if not changed:
        return [shape]
    if len(faces) == 1:
        return faces
    try:
        shell = Part.Shell(faces)
        if shell.isValid():
            return [shell]
    except Exception as _fw_err:
        _fw_log("parttools.py:132", _fw_err)
    return [Part.Compound(faces).sewShape() or Part.Compound(faces)]


def fill_holes(face):
    import Part
    new = Part.Face(face.Surface, face.OuterWire)
    try:
        new.validate()
    except Exception as _fw_err:
        _fw_log("parttools.py:142", _fw_err)
    return new


def delete_hole():
    picks = []
    for s in Gui.Selection.getSelectionEx():
        subs = [n for n in s.SubElementNames if n.startswith(("Face", "Edge"))]
        if subs:
            picks.append((s.Object, subs))
    if not picks:
        from . import pickfirst
        return pickfirst.ask("Delete Hole", "Hole edges (or faces with the holes) to delete", ("Edge", "Face"), delete_hole)
    doc = App.ActiveDocument
    doc.openTransaction("Delete Hole")
    try:
        obj = doc.addObject("Part::FeaturePython", "DeleteHole")
        DeleteHole(obj)
        if App.GuiUp:
            obj.ViewObject.Proxy = 0
        obj.Label = "Delete Hole"
        obj.Faces = picks
        doc.recompute()
        if App.GuiUp and obj.isValid():
            for link, _subs in picks:
                try:
                    link.ViewObject.Visibility = False      # the surface body is now the filled one
                except Exception as _fw_err:
                    _fw_log("parttools.py:169", _fw_err)
    except BaseException:
        try:
            doc.abortTransaction()
        except Exception:
            pass
        raise
    doc.commitTransaction()


# ------------------------------------------------------------------ Blend Curve
def _picked_edges():
    out = []
    for s in Gui.Selection.getSelectionEx():
        out += [(s.Object, n) for n in s.SubElementNames if n.startswith("Edge")]
    return out


def blend_curve():
    """FreeCAD's Surface Blend Curve wants its two edges picked first; with fewer, a pick PM asks for them."""
    if len(_picked_edges()) != 2:
        from . import pickfirst
        return pickfirst.ask("Blend Curve", "Two edges to join with a smooth curve", ("Edge",), blend_curve,
                             minimum=2, maximum=2)
    try:
        import SurfaceGui  # noqa: F401  (the Surface workbench's commands)
    except Exception as _fw_err:
        _fw_log("parttools.py:190", _fw_err)
    Gui.runCommand("Surface_BlendCurve", 0)
    doc.recompute()
    for src, _ in picks:
        # SolidWorks consumes the surface body it edits
        if not src.Shape.Solids and src.ViewObject is not None:
            src.ViewObject.Visibility = False
    doc.commitTransaction()
    return obj


# ------------------------------------------------------------------ Radiate Surface
class RadiateSurface:
    """Insert > Surface > Radiate: a surface running out from planar edges, in their plane, for
    a set distance (the faces between the edges and their 2D offset)."""

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyLinkSubList", "Edges", "Radiate Surface", "Edges to radiate from")
        obj.addProperty("App::PropertyLength", "Distance", "Radiate Surface", "How far the surface runs").Distance = 10.0
        obj.addProperty("App::PropertyBool", "Flip", "Radiate Surface", "Radiate to the other side")
        obj.addProperty("App::PropertyVector", "Normal", "Radiate Surface",
                        "Normal of the plane the surface runs in, for edges that do not set a plane themselves")
        obj.Normal = App.Vector(0, 0, 1)

    def execute(self, obj):
        solids = []
        for link, _subs in obj.Edges:
            try:
                solids += list(link.Shape.Solids)
            except Exception as _fw_err:
                _fw_log("parttools.py:221", _fw_err)
        obj.Shape = radiate(_linked_edges(obj.Edges), obj.Distance.Value * (-1 if obj.Flip else 1), obj.Normal,
                            solids=solids)

    def dumps(self):
        return None

    def loads(self, state):
        return None


def _linked_edges(links):
    edges = []
    for link, subs in links:
        for sub in subs:
            try:
                edges.append(link.Shape.getElement(sub))
            except Exception:
                edges.append(link.Shape.getElement(sub.split(".")[-1].lstrip("?")))
    return edges


def _away(edge, out, solids):
    """out, or -out when out runs over the part (SolidWorks radiates away from the part's faces)."""
    if not solids:
        return out
    import Part
    mid = edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2)
    step = max(edge.Length * 0.01, 1e-3)
    probe = Part.Vertex(mid + out * step)
    for solid in solids:
        try:
            if solid.isInside(probe.Point, 1e-7, True) and solid.distToShape(probe)[0] < 1e-6:
                return out * -1         # it would lie on one of the part's faces
        except Exception:
            continue
    return out


def radiate(edges, distance, normal=App.Vector(0, 0, 1), solids=None):
    import Part
    if not edges or abs(distance) < 1e-9:
        return Part.Shape()
    faces = []
    for group in Part.sortEdges(edges):
        wire = Part.Wire(group)
        if wire.findPlane() is not None:
            # sharp corners (join 2), like SolidWorks' radiate faces meeting at the corners
            res = wire.makeOffset2D(distance, 2, True, not wire.isClosed(), False)
            faces += res.Faces
            continue
        # straight edges set no plane: run each one out square to it, in the plane of `normal`
        for e in group:
            tangent = e.tangentAt((e.FirstParameter + e.LastParameter) / 2)
            out = normal.cross(tangent)
            if out.Length < 1e-9:
                raise ValueError("an edge runs along the plane's normal: pick edges that lie in the "
                                 "direction reference's plane")
            faces += e.extrude(_away(e, out.normalize(), solids) * distance).Faces
    return faces[0] if len(faces) == 1 else Part.makeShell(faces) if faces else Part.Shape()


def _plane_normal(picks):
    """Normal of a picked planar face or datum plane; else of a planar face next to the first edge."""
    import Part
    for obj, subs in picks:
        if obj.isDerivedFrom("App::Plane") or obj.TypeId == "PartDesign::Plane":
            return obj.Placement.Rotation.multVec(App.Vector(0, 0, 1))
    for obj, subs in picks:
        for sub in subs:
            if sub.startswith("Face"):
                f = obj.Shape.getElement(sub)
                if isinstance(f.Surface, Part.Plane):
                    return f.normalAt(0, 0)
    # the planar face most of the picked edges border (the top face for a picked top loop)
    count = []
    for obj, subs in picks:
        for sub in subs:
            if not sub.startswith("Edge"):
                continue
            e = obj.Shape.getElement(sub)
            for f in obj.Shape.ancestorsOfType(e, Part.Face):
                if not isinstance(f.Surface, Part.Plane):
                    continue
                for entry in count:
                    if entry[0].isSame(f):
                        entry[1] += 1
                        break
                else:
                    count.append([f, 1])
    if count:
        best = max(count, key=lambda entry: entry[1])[0]
        return best.normalAt(0, 0)
    return App.Vector(0, 0, 1)


def radiate_surface(distance=10.0):
    picks, refs = [], []
    for sel in Gui.Selection.getSelectionEx():
        subs = [n for n in sel.SubElementNames if n.startswith("Edge")]
        if subs:
            picks.append((sel.Object, subs))
        refs.append((sel.Object, list(sel.SubElementNames)))
    if not picks:
        from . import pickfirst
        return pickfirst.ask("Radiate Surface", "Edges to Radiate (in one plane)", ("Edge",),
                             lambda: radiate_surface(distance))
    doc = App.ActiveDocument
    doc.openTransaction("Radiate Surface")
    try:
        obj = doc.addObject("Part::FeaturePython", "RadiateSurface")
        RadiateSurface(obj)
        if App.GuiUp:
            obj.ViewObject.Proxy = 0
        obj.Label = "Radiate Surface"
        obj.Edges = picks
        obj.Normal = _plane_normal(refs)
        obj.Distance = distance
        doc.recompute()
    except BaseException:
        try:
            doc.abortTransaction()
        except Exception:
            pass
        raise
    doc.commitTransaction()
    return obj


# ------------------------------------------------------------------ Add Comment
def set_comment(obj, text):
    """SolidWorks' feature comment: kept in a Comment property and shown as the tree's
    description (Label2)."""
    if "Comment" not in obj.PropertiesList:
        obj.addProperty("App::PropertyString", "Comment", "Comment", "Comment on this item")
    obj.Comment = text
    obj.Label2 = text


def add_comment():
    picked = [s.Object for s in Gui.Selection.getSelectionEx()]
    if len(picked) != 1:
        QtWidgets.QMessageBox.information(Gui.getMainWindow(), "Add Comment", "Select one feature, then click Add Comment.")
        return
    obj = picked[0]
    text, ok = QtWidgets.QInputDialog.getMultiLineText(Gui.getMainWindow(), "Comment",
                                                       "Comment on %s" % obj.Label, getattr(obj, "Comment", ""))
    if not ok:
        return
    App.ActiveDocument.openTransaction("Add Comment")
    try:
        set_comment(obj, text)
    except BaseException:
        try:
            App.ActiveDocument.abortTransaction()
        except Exception:
            pass
        raise
    App.ActiveDocument.commitTransaction()


# ------------------------------------------------------------------ Save Bodies
FORMATS = {"FreeCAD part (*.FCStd)": ".FCStd", "STEP (*.step)": ".step", "STL (*.stl)": ".stl"}


def save_bodies(bodies, folder, ext=".FCStd"):
    """Use the same destination checks for the cut list and the task panel."""
    if ext not in FORMATS.values():
        raise ValueError("Choose a FreeCAD, STEP or STL output.")
    return save_bodies_to([(b, os.path.join(folder, _file_name(b) + ext)) for b in bodies])


def _plan_file(path, used, default=".FCStd"):
    from . import filecmds, filelock
    path = os.fsdecode(path)
    if not os.path.isabs(path) or not os.path.isdir(os.path.dirname(path)):
        raise ValueError("Choose an existing folder and a full file name for every output.")
    leaf = os.path.basename(path)
    if (not leaf or leaf.endswith((" ", ".")) or any(c in '\\/:*?"<>|' or ord(c) < 32 for c in leaf)
            or getattr(os.path, "isreserved", lambda p: False)(leaf)):
        raise ValueError("Use a plain file name for each body and assembly.")
    if not os.path.splitext(leaf)[1]:
        path += default
    suffix = os.path.splitext(path)[1].lower()
    if suffix not in (".fcstd", ".stl", ".step") or path.lower().endswith(".fcbak.fcstd"):
        raise ValueError("Use .FCStd, .step or .stl without a .FCBak suffix.")
    ticket = filecmds._pack_ticket(path, set())
    if ticket[0] in used:
        raise ValueError("Each body and the assembly need different names: %s" % path)
    if ticket[1] is not None or filelock.held_by_other(path):
        raise FileExistsError("Choose a new name. This output already exists or is locked: %s" % path)
    used.add(ticket[0])
    return path, suffix, ticket


def _output_stamp(path):
    from .asmpackgo import _packed_stamp
    stamp = _packed_stamp(path)
    if not stamp[1] or not stamp[2]:
        raise OSError("No complete output at %s" % path)
    return stamp


def _publish_body(plan, pending, stamp):
    from . import filecmds, filelock
    path, _, ticket = plan
    if filelock.held_by_other(path) or _output_stamp(pending) != stamp:
        raise OSError("The destination or staged file changed. Check %s" % path)
    filecmds._pack_commit(pending, path, ticket, set())
    if os.name != "nt":
        item = os.lstat(pending)
        if (item.st_nlink != 2 or not os.path.samefile(pending, path)
                or (item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns) != stamp):
            raise OSError("Check the new file and its private copy: %s" % path)
        os.unlink(pending)
    if _output_stamp(path) != stamp:
        raise OSError("The output changed after publication: %s" % path)


def _hidden_owner(doc, name, path, clean=True):
    from . import filecmds
    if (App.listDocuments().get(name) is not doc or doc.Partial
            or getattr(doc, 'Restoring', False) or getattr(doc, 'Recomputing', False)
            or doc.HasPendingTransaction or _booking(doc) or App.getActiveTransaction() is not None
            or filecmds._pack_key(doc.FileName) != filecmds._pack_key(path)):
        raise RuntimeError("Check the working document and finish any active edit.")
    if App.GuiUp:
        try:
            gui = Gui.getDocument(doc)
        except KeyError:
            gui = None  # hidden document without a GUI counterpart
        if gui is not None and (gui.getInEdit() or gui.activeView() is not None):
            raise RuntimeError("The working document is now in use.")
        if path and clean and gui is not None and gui.Modified:
            raise RuntimeError("The working document has unsaved edits.")
    return doc


def _private_document(tag, units=None):
    from . import scratchdoc
    active = units if units is not None else App.ActiveDocument
    before = dict(App.listDocuments())
    doc = App.newDocument(tag, hidden=True)
    name = doc.Name
    if name in before or any(prior is doc for prior in before.values()) or doc.Objects:
        raise RuntimeError("A new, empty document is required.")
    _hidden_owner(doc, name, "")
    if active is not None and scratchdoc.is_open(active):
        scratchdoc.match_units(doc, active)
    return _hidden_owner(doc, name, ""), name


def _close_private(doc, name, path):
    _hidden_owner(doc, name, path)
    if doc.InList or doc.UndoCount or getattr(doc, "RedoCount", 0) or doc.isTouched():
        raise RuntimeError("The working document has references or edits. Review it before closing.")
    if App.closeDocument(name) is False or name in App.listDocuments():
        raise RuntimeError("Could not confirm closure of the working document.")


class _DerivedPart:
    """A selected solid from the Solid Bodies folder, including a plain imported solid."""

    def __init__(self, label, shape, source):
        self.Label, self.Shape, self.source = label, shape, source


def _write_body(b, pending, suffix, consume, label, units):
    if b.Shape.isNull() or not b.Shape.Solids:
        raise ValueError("The selected body no longer contains a solid.")
    if suffix == ".step":
        return b.Shape.exportStep(pending)
    if suffix == ".stl":
        import Mesh
        import MeshPart
        mesh = MeshPart.meshFromShape(Shape=b.Shape, LinearDeflection=0.05, AngularDeflection=0.3)
        return Mesh.Mesh(mesh).write(pending)
    source = None if consume else _link_source(b)
    if source is not None:
        from . import createassembly
        createassembly._require_source(source)
    doc, name = _private_document("SWSaveBody", units)
    first = None
    if source is not None:
        # Give XLink an owner beside its eventual destination before binding the source.
        if os.path.lexists(pending) or doc.saveAs(pending) is False:
            raise OSError("Could not initialize the staged part.")
        _hidden_owner(doc, name, pending)
        first = _output_stamp(pending)
        if doc.Objects:
            raise RuntimeError("The new part changed while preparing its references.")
        obj = _linked_body(doc, b, source)
    elif isinstance(b, _DerivedPart):
        base = doc.addObject("Part::Feature", "Imported")
        base.Shape = b.Shape.copy()
        obj = doc.addObject("PartDesign::Body", "Body")
        obj.BaseFeature = base
    else:
        obj = doc.addObject("Part::Feature", "Body")
        obj.Shape = b.Shape.copy()
    doc.Label = label
    obj.Label = b.Label if isinstance(b, _DerivedPart) else label
    doc.recompute()
    bound = pending if first is not None else ""
    _hidden_owner(doc, name, bound, clean=False)
    if (doc.getObject(obj.Name) is not obj or "Invalid" in obj.State or obj.Shape.isNull()
            or not obj.Shape.Solids or not obj.Shape.isValid()):
        raise ValueError("Check the new body's geometry.")
    objects = [(o.Name, o) for o in doc.Objects]
    if (source is None and not isinstance(b, _DerivedPart) and len(objects) != 1):
        raise ValueError("Unexpected objects in the independent copy.")
    if first is not None:
        createassembly._require_source(source)
        if (obj.BaseFeature.Source is not source[0] or _output_stamp(pending) != first
                or doc.save() is False):
            raise OSError("The linked body could not be saved.")
    elif os.path.lexists(pending) or doc.saveCopy(pending) is False:
        raise OSError("The body could not be saved.")
    stamp = _output_stamp(pending)
    _hidden_owner(doc, name, bound)
    if (len(doc.Objects) != len(objects) or any(doc.getObject(k) is not o for k, o in objects)
            or (source is not None and obj.BaseFeature.Source is not source[0])):
        raise RuntimeError("The working part changed during Save.")
    _close_private(doc, name, bound)
    if _output_stamp(pending) != stamp:
        raise OSError("The part file changed during Close.")


def _link_source(b):
    """(PartDesign Body, solid name, index) a saved body follows, or None (SolidWorks' Save Bodies makes derived
    parts: each new part keeps a link to its body in the original part and follows it on rebuild)."""
    b = getattr(b, "source_row", b)
    if isinstance(b, _DerivedPart):
        return b.source
    if isinstance(b, _SolidRow):
        return (b.body, b.Label, b.index)
    if getattr(b, "TypeId", "") == "PartDesign::Body":
        return (b, "", 0)
    return None


def _linked_body(doc, b, source):
    """The new part: a Body whose base feature is a linked stock of the original body (createassembly.LinkedStock,
    as Insert into New Part makes)."""
    from . import createassembly
    body, solid_name, index = source
    stock = doc.addObject("Part::FeaturePython", "Stock")
    createassembly.LinkedStock(stock)
    createassembly._bind_stock(stock, body, required=True)
    createassembly.watch_sources()
    stock.SolidName = solid_name or ""
    stock.Index = int(index or 0)
    stock.BreakLink = False
    stock.Shape = b.Shape.copy()
    stock.Label = "Stock-" + b.Label
    try:
        if stock.ViewObject is not None:
            stock.ViewObject.Proxy = 0
            stock.ViewObject.Visibility = False
    except Exception as _fw_err:
        _fw_log("parttools.py:save link view", _fw_err)
    new = doc.addObject("PartDesign::Body", "Body")
    new.BaseFeature = stock
    new.Label = b.Label
    return new


def _booking(doc):
    if hasattr(doc, "getBookedTransactionID"):
        return doc.getBookedTransactionID() or None
    active = App.getActiveTransaction()
    return active[1] if active else None


def _pin_row(row):
    body = row.body if isinstance(row, _SolidRow) else row
    return body, body.Name, body.Shape, body.Label


def _current_row(doc, row, pin, groups):
    body, name, shape, label = pin
    if (doc.getObject(name) is not body or body.Document is not doc or body.Label != label
            or "Invalid" in body.State or not shape.isEqual(body.Shape)):
        raise ValueError("The original body changed. Reopen Save Bodies to review your selection.")
    if isinstance(row, _SolidRow):
        from . import multibody as MB
        if name not in groups:
            groups[name] = MB.solids(body)
        parts = groups[name]
        if (row.body is not body or not 0 <= row.index < len(parts)
                or not row.original.isEqual(parts[row.index][1])):
            raise ValueError("The original solid changed. Reopen Save Bodies.")
    return body


def _check_copy(row, output):
    """Require a readable, independent copy before any removal from the original."""
    from . import filecmds, filelock
    import math
    path, stamp = output
    if filecmds._pack_ticket(path, set())[1] != stamp or filelock.held_by_other(path):
        raise OSError("A saved part changed or is in use: %s" % path)
    before = dict(App.listDocuments())
    saved = App.openDocument(path, hidden=True)
    name = saved.Name
    if name in before or any(saved is old for old in before.values()):
        raise RuntimeError("FreeCAD returned an existing model. It has been left open.")
    _hidden_owner(saved, name, path)
    if len(saved.Objects) != 1 or saved.Objects[0].TypeId != "Part::Feature":
        raise ValueError("Check the structure of the saved part at %s" % path)
    expected, actual = row.Shape, saved.Objects[0].Shape
    if (actual.isNull() or "Invalid" in saved.Objects[0].State or not actual.isValid()
            or len(actual.Solids) != len(expected.Solids)
            or len(actual.Faces) != len(expected.Faces)
            or not math.isclose(actual.Volume, expected.Volume, rel_tol=1e-7, abs_tol=1e-9)
            or not math.isclose(actual.Area, expected.Area, rel_tol=1e-7, abs_tol=1e-9)
            or any(not math.isclose(getattr(actual.BoundBox, key), getattr(expected.BoundBox, key),
                                    rel_tol=1e-7, abs_tol=1e-5)
                   for key in ("XMin", "YMin", "ZMin", "XMax", "YMax", "ZMax"))):
        raise ValueError("Check the geometry of the saved part at %s" % path)
    _close_private(saved, name, path)
    _verify_outputs([output])


class SaveBodiesPage:
    """SolidWorks' Save Bodies PropertyManager in the task pane: Resulting Parts (a file path per
    body, ticked bodies are saved), Hide bodies, Consume cut bodies and Create Assembly, with OK
    and Cancel (it was a modal dialog)."""

    def __init__(self):
        from .evaluate import _solids_of
        doc = App.ActiveDocument
        self.doc = doc
        self.bodies = _save_rows(doc, [o for o in doc.Objects if _solids_of(o)
                                       and not any(p.isDerivedFrom("PartDesign::Body") for p in o.InList)])
        self._source = doc.Name, doc.FileName
        self._pins = {id(b): _pin_row(b) for b in self.bodies}
        self._saving = False
        form = QtWidgets.QWidget()
        form.setWindowTitle("Save Bodies")
        form.setObjectName("SWSaveBodiesPM")
        lay = QtWidgets.QVBoxLayout(form)
        lay.addWidget(QtWidgets.QLabel("Resulting Parts"))
        start = os.path.dirname(doc.FileName) if doc.FileName else os.path.expanduser("~")
        self.table = QtWidgets.QTableWidget(len(self.bodies), 2)
        self.table.setObjectName("SWSaveBodiesParts")
        self.table.setHorizontalHeaderLabels(["Body", "File"])
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.verticalHeader().setVisible(False)
        for r, b in enumerate(self.bodies):
            it = QtWidgets.QTableWidgetItem(b.Label)
            it.setFlags((it.flags() | QtCore.Qt.ItemIsUserCheckable) & ~QtCore.Qt.ItemIsEditable)
            it.setCheckState(QtCore.Qt.Checked)
            self.table.setItem(r, 0, it)
            self.table.setItem(r, 1, QtWidgets.QTableWidgetItem(os.path.join(start, _file_name(b) + ".FCStd")))
        self.table.cellDoubleClicked.connect(self._browse)
        lay.addWidget(self.table, 1)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Save as"))
        self.fmt = QtWidgets.QComboBox()
        self.fmt.setObjectName("SWSaveBodiesFormat")
        self.fmt.addItems(list(FORMATS))
        self.fmt.currentTextChanged.connect(self._format)
        row.addWidget(self.fmt, 1)
        lay.addLayout(row)
        self.hide = QtWidgets.QCheckBox("Hide bodies")
        self.hide.setObjectName("SWSaveBodiesHide")
        self.hide.setToolTip("Hide the saved bodies in this part")
        self.consume = QtWidgets.QCheckBox("Consume cut bodies")
        self.consume.setObjectName("SWSaveBodiesConsume")
        self.consume.setToolTip("Remove selected bodies after reopening their independent FreeCAD copies. "
                                "Keep a backup of the original feature history.")
        lay.addWidget(self.hide)
        lay.addWidget(self.consume)
        self.assembly = QtWidgets.QGroupBox("Create Assembly")
        self.assembly.setObjectName("SWSaveBodiesAssembly")
        self.assembly.setCheckable(True)
        self.assembly.setChecked(False)
        alay = QtWidgets.QHBoxLayout(self.assembly)
        self.asm_path = QtWidgets.QLineEdit(os.path.join(start, (doc.Label or "Part") + "_Assembly.FCStd"))
        self.asm_path.setObjectName("SWSaveBodiesAssemblyPath")
        browse = QtWidgets.QPushButton("Browse...")
        browse.clicked.connect(self._browse_assembly)
        alay.addWidget(self.asm_path, 1)
        alay.addWidget(browse)
        lay.addWidget(self.assembly)
        self.note = QtWidgets.QLabel("")
        self.note.setTextFormat(QtCore.Qt.PlainText)
        self.note.setWordWrap(True)
        lay.addWidget(self.note)
        self.form = form

    # ---- table
    def _format(self, text):
        ext = FORMATS.get(text, ".FCStd")
        for r in range(self.table.rowCount()):
            it = self.table.item(r, 1)
            it.setText(os.path.splitext(it.text())[0] + ext)

    def _browse(self, row, col):
        if col != 1:
            return
        it = self.table.item(row, 1)
        path, _f = QtWidgets.QFileDialog.getSaveFileName(Gui.getMainWindow(), "Save Body", it.text())
        if path:
            it.setText(path)

    def _browse_assembly(self):
        path, _f = QtWidgets.QFileDialog.getSaveFileName(Gui.getMainWindow(), "Assembly", self.asm_path.text(),
                                                         "FreeCAD (*.FCStd)")
        if path:
            self.asm_path.setText(path)

    def chosen(self):
        return [(b, self.table.item(r, 1).text()) for r, b in enumerate(self.bodies)
                if self.table.item(r, 0).checkState() == QtCore.Qt.Checked]

    # ---- task panel
    def getStandardButtons(self):
        both = QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel
        return int(getattr(both, "value", both))

    def _choices(self):
        return (tuple((id(b), path) for b, path in self.chosen()),
                self.asm_path.text() if self.assembly.isChecked() else None,
                self.consume.isChecked(), self.hide.isChecked(), self.fmt.currentText())

    def _review(self, choices, transaction=None, active=True):
        from . import filecmds, filelock
        name, path = self._source
        doc = self.doc
        if (App.listDocuments().get(name) is not doc or doc.FileName != path
                or (App.ActiveDocument is not doc and (active or App.ActiveDocument is not None))
                or doc.Partial or getattr(doc, "Restoring", False) or getattr(doc, "Recomputing", False)
                or self._choices() != choices or not self.form.isVisible()):
            raise ValueError("The source or selection changed. Review the files and reopen Save Bodies.")
        if (_booking(doc) != transaction or (transaction is None and
                (doc.HasPendingTransaction or App.getActiveTransaction() is not None))):
            raise RuntimeError("Review the active edit in the original document.")
        if choices[2] or choices[3]:
            gui = Gui.getDocument(doc)
            if (gui is None or gui.getInEdit() or filecmds.is_read_only(doc)
                    or (path and filelock.enabled() and filelock.held_by_other(path))):
                raise ValueError("Finish the current edit and check that the original is writable.")
        if choices[2] and (not doc.UndoMode or doc.InList):
            raise ValueError("Consume requires Undo and an original without dependent documents.")

    def _consume(self, choices, groups, outputs):
        doc = self.doc
        name, path = self._source
        original = {o.Name: o for o in doc.Objects}
        doc.openTransaction("Save Bodies")
        mine = _booking(doc)
        if mine is None:
            raise RuntimeError("Could not confirm the Save Bodies transaction. Review the model.")
        removed, added = [], []
        try:
            for key, rows in groups.items():
                self._review(choices, mine)
                pieces = {}
                for row in rows:
                    body = _current_row(doc, row, self._pins[id(row)], pieces)
                if body.InList or original.get(key) is not body:
                    raise ValueError("Another feature depends on this body or the original changed.")
                if isinstance(rows[0], _SolidRow):
                    added.append((body, _delete_solids(body, [r.index for r in rows],
                                                       [r.original for r in rows])))
                else:
                    doc.removeObject(key)
                    if doc.getObject(key) is not None:
                        raise ValueError("Could not remove the selected body.")
                    removed.append(key)
            self._review(choices, mine)
            doc.recompute()
            self._review(choices, mine)
            if (any(doc.getObject(k) is not obj for k, obj in original.items() if k not in removed)
                    or any(doc.getObject(k) is not None for k in removed)
                    or any(body.Tip is not feature or "Invalid" in feature.State
                           for body, feature in added)
                    or any("Invalid" in obj.State for obj in doc.Objects)):
                raise ValueError("Additional objects changed or a feature failed. Check the original.")
            _verify_outputs(outputs)
            self._review(choices, mine)
            if doc.commitTransaction() is False or _booking(doc) == mine:
                raise RuntimeError("Could not confirm completion of Save Bodies.")
        except BaseException:
            if (App.listDocuments().get(name) is doc and doc.FileName == path
                    and _booking(doc) == mine):
                doc.abortTransaction()
            else:
                App.Console.PrintWarning("Save Bodies transaction changed. Inspect the open models.\n")
            raise

    def accept(self):
        if self._saving:
            return False
        self._saving = True
        try:
            picked = self.chosen()
            choices = self._choices()
            _, assembly, consume, hide, fmt = choices
            if not picked:
                raise ValueError("Tick at least one body under Resulting Parts.")
            groups = {}

            def review(active=False):
                self._review(choices, active=active)
                pieces = {}
                groups.clear()
                for row, _ in picked:
                    body = _current_row(self.doc, row, self._pins[id(row)], pieces)
                    if consume and body.InList:
                        raise ValueError("Another object depends on this body. Clear Consume cut bodies.")
                    groups.setdefault(body.Name, []).append(row)
                if consume and any(len(groups[k]) >= len(v) for k, v in pieces.items()):
                    raise ValueError("Keep at least one solid in each multibody part or clear Consume cut bodies.")

            review(True)
            outputs = _save_set(picked, assembly, consume, FORMATS[fmt], review)
            review(True)
            if consume:
                for (row, _), output in zip(picked, outputs):
                    _check_copy(row, output)
                if App.ActiveDocument is None and App.listDocuments().get(self._source[0]) is self.doc:
                    App.setActiveDocument(self._source[0])
                review(True)
                _verify_outputs(outputs)
                self._consume(choices, groups, outputs)
            elif hide:
                _verify_outputs(outputs)
                for row, _ in picked:
                    self._review(choices)
                    body = _current_row(self.doc, row, self._pins[id(row)], {})
                    target = row.row if isinstance(row, _SolidRow) else body
                    if target is None:
                        continue
                    if (self.doc.getObject(target.Name) is not target
                            or (isinstance(row, _SolidRow) and
                                (target.Body != body.Name or target.Index != row.index))):
                        raise ValueError("The visibility target changed.")
                    target.ViewObject.Visibility = False
        except Exception as error:
            self.note.setText("Save Bodies stopped. Check the original and any files already written. %s" % error)
            return False
        finally:
            self._saving = False
        Gui.getMainWindow().statusBar().showMessage("Saved %d bodies" % len(picked), 6000)
        if self.form.isVisible():
            Gui.Control.closeDialog()
        return True

    def reject(self):
        if self._saving:
            return False
        Gui.Control.closeDialog()
        return True


class _SolidRow:
    """One solid body of a PartDesign Body (Solid Bodies folder), as Save Bodies lists it."""

    def __init__(self, body, index, name, shape, row):
        self.body, self.index, self.row = body, index, row
        self.Label = name
        self.Name = "%s_%d" % (body.Name, index + 1)
        self.Shape = shape


def _save_rows(doc, objects):
    """SolidWorks lists every solid body: a PartDesign Body with several solids gives a row per solid,
    named as in the Solid Bodies folder."""
    out = []
    try:
        from . import multibody as MB
    except Exception:
        MB = None
    for o in objects:
        if MB is None or o.TypeId != "PartDesign::Body":
            out.append(o)
            continue
        try:
            found = MB.solids(o)
        except Exception:
            found = []
        if len(found) < 2:
            out.append(o)
            continue
        rows = {}
        for r in MB.rows(doc):
            if r.Body == o.Name:
                rows.setdefault(r.Index, r)
        for i, (name, solid) in enumerate(found):
            s = solid.copy()
            s.Placement = o.Placement.multiply(s.Placement)
            out.append(_SolidRow(o, i, name.replace("\u200b", "") or "Body%d" % (i + 1), s, rows.get(i)))
            out[-1].original = solid
    return out


def _delete_solids(body, indices, expected):
    """Consume cut bodies for solids of a multibody Body: a Body-Delete/Keep at the end of its history."""
    from . import multibody as MB
    doc = body.Document
    MB._fix_compound(body)
    pieces = [s for _n, s in MB.solids(body)]
    if (not indices or len(set(indices)) != len(indices) or len(indices) >= len(pieces)
            or len(indices) != len(expected)
            or any(not 0 <= i < len(pieces) or not s.isEqual(pieces[i])
                   for i, s in zip(indices, expected))):
        raise ValueError("The solid selection changed.")
    refs = [MB.ref_text(i, pieces[i]) for i in indices]
    if [MB.resolve(ref, pieces) for ref in refs] != indices:
        raise ValueError("Cannot distinguish the selected solids. Clear Consume cut bodies.")
    obj = doc.addObject("PartDesign::FeaturePython", "DeleteKeep")
    MB.DeleteKeep(obj)
    if App.GuiUp:
        MB.BodyOpView(obj.ViewObject)
    try:
        from . import naming
        obj.Label = naming.next_label(doc, MB.DeleteKeep.TITLE)
    except Exception:
        obj.Label = MB.DeleteKeep.TITLE + "1"
    body.addObject(obj)
    obj.Bodies = refs
    obj.Keep = False
    doc.recompute()
    base = MB._base_solids(obj)
    if ("Invalid" in obj.State or body.Tip is not obj or len(base) != len(pieces)
            or any(not a.isEqual(b) for a, b in zip(base, pieces))
            or len(obj.Shape.Solids) != len(pieces) - len(indices)):
        raise ValueError("Could not confirm which solids were removed.")
    return obj


def _file_name(b):
    return "".join(ch if ch.isalnum() or ch in "-_ ." else "_" for ch in b.Label).strip() or b.Name


def _verify_outputs(outputs):
    for path, stamp in outputs:
        if _output_stamp(path) != stamp:
            raise OSError("A saved file changed. Check %s" % path)


def _assembly_output(plan, parts):
    from . import filecmds, filelock
    target, suffix, _ = plan
    if suffix != ".fcstd" or not parts or any(not path.lower().endswith(".fcstd") for path, _ in parts):
        raise ValueError("Create Assembly requires a FreeCAD part file for every selected body.")
    _verify_outputs(parts)
    pending = filecmds._pack_pending(target)
    asm, name = _private_document("SWSaveBodiesAsm")
    if (filecmds._pack_key(pending) == filecmds._pack_key(target)
            or os.path.lexists(pending) or asm.saveAs(pending) is False):
        raise OSError("Could not create the private assembly.")
    first = _output_stamp(pending)
    opened, links = [], []
    for path, stamp in parts:
        _hidden_owner(asm, name, pending, clean=False)
        # Decline an existing open file even if the host would return it.
        if filecmds._pack_ticket(path, set())[1] != stamp or filelock.held_by_other(path):
            raise OSError("A saved part changed or is in use: %s" % path)
        before = dict(App.listDocuments())
        src = App.openDocument(path, hidden=True)
        key = src.Name
        if key in before or any(src is obj for obj in before.values()):
            raise RuntimeError("FreeCAD returned an existing part. It has been left open.")
        _hidden_owner(src, key, path)
        if _output_stamp(path) != stamp:
            raise OSError("A part changed while opening: %s" % path)
        opened.append((src, key, path))
        obj = next((o for o in src.Objects if o.TypeId == "PartDesign::Body"),
                   src.Objects[0] if src.Objects else None)
        if obj is None or "Invalid" in obj.State or obj.Shape.isNull():
            raise RuntimeError("The part did not reopen with a body: %s" % path)
        _hidden_owner(asm, name, pending, clean=False)
        link = asm.addObject("App::Link", obj.Name)
        link.LinkedObject = obj
        link.Label = obj.Label
        links.append((link, obj))
        if link.LinkedObject is not obj:
            raise RuntimeError("The component could not be linked.")
    asm.recompute()
    _hidden_owner(asm, name, pending, clean=False)
    for src, key, path in opened:
        _hidden_owner(src, key, path)
    _verify_outputs(parts)
    if (len(asm.Objects) != len(parts) or any("Invalid" in o.State for o in asm.Objects)
            or any(asm.getObject(link.Name) is not link or link.LinkedObject is not obj
                   for link, obj in links)
            or _output_stamp(pending) != first or asm.save() is False):
        raise OSError("Review the incomplete assembly at %s" % pending)
    stamp = _output_stamp(pending)
    if (len(asm.Objects) != len(links) or any(asm.getObject(link.Name) is not link
            or link.LinkedObject is not obj for link, obj in links)):
        raise RuntimeError("The assembly changed during Save. Review its links.")
    _close_private(asm, name, pending)
    for src, key, path in opened:
        if App.listDocuments().get(key) is src:
            _close_private(src, key, path)
    _verify_outputs(parts)
    _publish_body(plan, pending, stamp)
    return target, stamp


def make_assembly(path, parts):
    """Create a new assembly without taking ownership of existing open documents."""
    plan = _plan_file(path, set())
    files = [(p, _output_stamp(p)) for p in parts]
    return _assembly_output(plan, files)[0]


def _save_set(picked, assembly=None, consume=False, default=".FCStd", review=lambda: None):
    from . import filecmds
    used = set()
    jobs = [(b, _plan_file(path, used, default)) for b, path in picked]
    plan = _plan_file(assembly, used) if assembly is not None else None
    if not jobs:
        if assembly or consume:
            raise ValueError("Select bodies before saving.")
        return []
    if plan and (plan[1] != ".fcstd" or any(p[1] != ".fcstd" for _, p in jobs)):
        raise ValueError("Choose FreeCAD part files and an .FCStd assembly, or clear Create Assembly.")
    if consume and any(p[1] != ".fcstd" for _, p in jobs):
        raise ValueError("Choose editable FreeCAD parts or clear Consume cut bodies.")
    if App.getActiveTransaction() is not None:
        raise RuntimeError("Finish the current edit before saving bodies.")
    active = App.ActiveDocument
    staged, published = [], []
    try:
        review()
        for row, output in jobs:
            path, suffix, _ = output
            pending = filecmds._pack_pending(path)
            if filecmds._pack_key(pending) in used or os.path.lexists(pending):
                raise FileExistsError("Could not reserve a separate working filename.")
            label = os.path.splitext(os.path.basename(path))[0]
            if _write_body(row, pending, suffix, consume, label, active) is False:
                raise OSError("The writer declined %s" % path)
            staged.append((output, pending, _output_stamp(pending)))
        review()
        for output, pending, stamp in staged:
            _publish_body(output, pending, stamp)
            published.append((output[0], stamp))
        if plan:
            published.append(_assembly_output(plan, published))
        _verify_outputs(published)
    except Exception as error:
        if published:
            App.Console.PrintWarning("FreeCAD: already saved: %s\n" % ", ".join(p for p, _ in published))
        raise RuntimeError("Check the destination folder for partial results. %s" % error) from error
    finally:
        if (active is not None and App.ActiveDocument is None
                and any(d is active for d in App.listDocuments().values())):
            App.setActiveDocument(active.Name)
    return published


def save_bodies_to(picked):
    """Write exact file selections, preserving valid punctuation and dotted stems."""
    return [path for path, _ in _save_set(picked)]


def save_bodies_command():
    if Gui.Control.activeDialog():
        return None
    page = SaveBodiesPage()
    if not page.bodies:
        Gui.getMainWindow().statusBar().showMessage("Save Bodies: there are no bodies to save.", 6000)
        return None
    Gui.Control.showDialog(page)
    return page


# ------------------------------------------------------------------ commands
COMMANDS = {
    "SWStyle_InvertSelection": ("Invert Selection", "Selects every other face, edge or body of the same kind instead.",
                                invert_selection, lambda: bool(Gui.Selection.getSelectionEx())),
    "SWStyle_DeleteHole": ("Delete Hole", "Fills the holes of a surface face.", delete_hole,
                           lambda: App.ActiveDocument is not None),
    "SWStyle_BlendCurve": ("Blend Curve", "A smooth curve joining two edges.", blend_curve,
                           lambda: App.ActiveDocument is not None),
    "SWStyle_SaveBodies": ("Save Bodies", "Saves the part's bodies as separate files.", save_bodies_command,
                           lambda: App.ActiveDocument is not None),
    "SWStyle_RadiateSurface": ("Radiate Surface", "Makes a surface running out from planar edges, in their plane.",
                               radiate_surface, lambda: App.ActiveDocument is not None),
    "SWStyle_AddComment": ("Add Comment", "Adds a comment to the selected feature.", add_comment,
                           lambda: len(Gui.Selection.getSelectionEx()) == 1),
}


class _Cmd:
    def __init__(self, name):
        self.name = name

    def GetResources(self):
        menu, tip, _, _ = COMMANDS[self.name]
        resources = {"MenuText": menu, "ToolTip": tip}
        if self.name == "SWStyle_BlendCurve":
            from . import icons
            resources["Pixmap"] = icons.pixmap_path("SKETCH_SPLINE")
        return resources

    def Activated(self):
        COMMANDS[self.name][2]()

    def IsActive(self):
        try:
            return bool(COMMANDS[self.name][3]()) and not Gui.Control.activeDialog()
        except Exception:
            return False


_installed = False


def install():
    global _installed
    if _installed:
        return
    try:
        from . import comments      # SolidWorks' Comment window and Comments folder
        comments.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: comments: %s\n" % error)
    for name in COMMANDS:
        if Gui.Command.get(name) is None:
            Gui.addCommand(name, _Cmd(name))
    _installed = True
