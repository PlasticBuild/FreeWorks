# SPDX-License-Identifier: LGPL-2.1-or-later
"""Planar Surface (Surface-Plane): a flat face bounded by a closed sketch or by closed edges.

FreeCAD's Part_MakeFace takes whole objects only. SolidWorks' Planar Surface takes the edges of
other surfaces and sketch segments together, such as a car body's open end closed by a floor line.
This feature joins the picked edges into closed loops and fills them with one flat face. Loops
inside the outer loop become holes."""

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

from . import ownframe

TITLE = "Surface-Plane"
BOX = "Bounding Entities"
WHAT = "Select a closed sketch, or edges that make a closed loop."
GAP = 1e-4          # ends closer than this count as joined, mm


def _edges(links, feature=None):
    out = []
    for obj, subs in links or []:
        for sub in subs or [""]:
            try:
                if "?" in sub or (not sub and len(subs or []) > 1):
                    raise ValueError(sub)
                shape = ownframe.shape(obj, feature)
                edges = (shape.getElement(sub) if sub else shape).Edges
                if not edges:
                    raise ValueError(sub)
                out.extend(e.copy() for e in edges)
            except Exception as error:
                raise RuntimeError("Planar Surface lost a boundary. Restore the earlier feature "
                                   "or edit Bounding Entities and select the loop again.") from error
    return out


def build(edges):
    """One flat face bounded by edges (several closed loops: the outer one with holes)."""
    import Part
    if not edges:
        raise RuntimeError(WHAT)
    try:
        groups = Part.sortEdges(edges, GAP)
    except TypeError:
        groups = Part.sortEdges(edges)
    wires = []
    for g in groups:
        w = Part.Wire(g)
        if not w.isClosed():
            try:
                w.fixWire(None, GAP)
            except Exception as _fw_err:
                _fw_log("planarsurface.py:58", _fw_err)
        if not w.isClosed():
            raise RuntimeError("The edges do not make a closed loop: pick the edges all the way round.")
        wires.append(w)
    try:
        face = Part.makeFace(wires, "Part::FaceMakerBullseye")
    except Exception:
        if len(wires) != 1:
            raise RuntimeError("Unable to build all boundary loops. Check the holes and their plane.")
        face = Part.Face(wires[0])
    faces = face.Faces
    if not faces or any(type(f.Surface).__name__ != "Plane" for f in faces):
        raise RuntimeError("The loop is not flat: a Planar Surface needs edges in one plane.")
    if len(faces) == 1:
        return faces[0]
    return Part.makeCompound(faces)


def missing_boundary(surface):
    return not surface.Bounding or any("?" in sub for _, names in surface.Bounding for sub in names or [])


class PlanarSurface:
    FRAME_FROM = ("Bounding",)

    def __init__(self, obj):
        obj.Proxy = self
        self.setup(obj)

    def setup(self, obj):
        # Global links: the sketch may sit inside a Body while the surface does not, and a
        # plain link then warns "go out of the allowed scope" on every recompute.
        kept = None
        if "Bounding" in obj.PropertiesList and obj.getTypeIdOfProperty("Bounding") != "App::PropertyLinkSubListGlobal":
            try:
                kept = list(obj.Bounding)
                obj.removeProperty("Bounding")
            except Exception:
                return
        if "Bounding" not in obj.PropertiesList:
            obj.addProperty("App::PropertyLinkSubListGlobal", "Bounding", "Planar Surface",
                            "Bounding entities: a closed sketch, or edges that make a closed loop")
            if kept:
                obj.Bounding = kept

    @ownframe.worked
    def execute(self, obj):
        try:
            ownframe.put(obj, build(_edges(obj.Bounding)))
        except Exception:
            import Part
            if not obj.Shape.isNull():
                obj.Shape = Part.Shape()
            raise

    def onDocumentRestored(self, obj):
        self.setup(obj)
        # Older files can hold a valid-looking filled surface with a missing inner edge.
        if missing_boundary(obj):
            import Part
            if not obj.Shape.isNull():
                obj.Shape = Part.Shape()

    def mustExecute(self, obj):
        return missing_boundary(obj) and obj.isValid() or ownframe.left_behind(obj)

    def dumps(self):
        return None

    def loads(self, state):
        return None


class View:
    def __init__(self, vobj):
        vobj.Proxy = self

    def attach(self, vobj):
        self.Object = vobj.Object

    def getIcon(self):
        return ":/icons/Part_MakeFace.svg"

    def claimChildren(self):
        """The sketch the surface is made from stands under it in the tree (SolidWorks)."""
        obj = getattr(self, "Object", None)
        return _sketches(obj) if obj is not None else []

    def setEdit(self, vobj, mode=0):
        if mode != 0:
            return None
        import FreeCADGui as Gui
        obj = vobj.Object
        Gui.Selection.clearSelection()
        obj.Document.openTransaction("Edit " + obj.Label)
        try:
            Gui.Control.showDialog(Panel(obj, False))
        except BaseException:
            obj.Document.abortTransaction()
            raise
        _keys_to_view()
        return True

    def unsetEdit(self, vobj, mode=0):
        return True

    def doubleClicked(self, vobj):
        import FreeCADGui as Gui
        Gui.ActiveDocument.setEdit(vobj.Object.Name, 0)
        return True

    def onDelete(self, vobj, subelements):
        """The sketch the surface was made from shows again (SolidWorks)."""
        try:
            from . import surfacefeatures
            if hasattr(vobj.Object, "FwTaken"):
                surfacefeatures.give_back(vobj.Object)
            else:                                   # made by an older version
                for sketch in _sketches(vobj.Object):
                    surfacefeatures.let_go(vobj.Object, sketch.Name)
        except Exception as _fw_err:
            _fw_log("planarsurface.onDelete", _fw_err)
        return True

    def dumps(self):
        return None

    def loads(self, state):
        return None


def _sketches(obj):
    return [o for o, _ in obj.Bounding or [] if o.isDerivedFrom("Sketcher::SketchObject")]


def _new(doc):
    from . import naming
    obj = doc.addObject("Part::FeaturePython", "PlanarSurface")
    PlanarSurface(obj)
    if App.GuiUp and obj.ViewObject is not None:
        View(obj.ViewObject)
    try:
        obj.Label = naming.next_label(doc, TITLE)
    except Exception:
        obj.Label = TITLE + "1"
    from . import surfacefeatures
    surfacefeatures.begin(obj)
    return obj


def make(doc, links):
    """A Planar Surface from links [(object, [subs])]."""
    obj = _new(doc)
    obj.Bounding = links
    doc.recompute()
    _absorb(obj)
    return obj


def _absorb(obj):
    """SolidWorks: the sketch a Planar Surface is made from is absorbed and hidden, so later picks
    on the surface's edges land on the surface, not on the sketch under it. One that is taken out shows again."""
    if not App.GuiUp or obj.Shape.isNull() or not obj.Shape.Faces:
        return
    from . import surfacefeatures
    surfacefeatures.take(obj, _sketches(obj))


def picked_links():
    """{object: [element, ...]} of the selection, each sub path resolved to the object it names: a
    sketch inside a body comes back as (Body, "Outline.") and must be the sketch itself, as in
    simplefeature.preselected."""
    import FreeCADGui as Gui
    links = {}
    for s in Gui.Selection.getSelectionEx("", 0):
        doc = s.Object.Document
        for sub in s.SubElementNames or [""]:
            parts = sub.split(".")
            holder = s.Object
            for name in parts[:-1]:
                found = doc.getObject(name)
                if found is not None:
                    holder = found
            subs = links.setdefault(holder, [])
            if parts[-1] not in subs:
                subs.append(parts[-1])
    return links


def whole_sketches(links):
    """pkg470: SolidWorks takes the sketch when one of its segments is clicked for Bounding Entities: picked
    sketch segments that do not close a loop on their own stand for their whole (closed) sketch."""
    out = {}
    for o, subs in links.items():
        edges = [s for s in subs if s.startswith("Edge")]
        if o.isDerivedFrom("Sketcher::SketchObject") and edges and len(edges) == len(subs):
            try:
                build(_edges([(o, edges)]))
            except Exception:
                try:
                    build(_edges([(o, [""])]))
                    out[o] = [""]
                    continue
                except Exception as _fw_err:
                    _fw_log("planarsurface.whole_sketches", _fw_err)
        out[o] = subs
    return out


def from_selection():
    """The command with the bounding entities picked: makes the surface (one Undo step)."""
    import FreeCADGui as Gui
    doc = App.ActiveDocument
    links = whole_sketches(picked_links())
    if doc is None or not links:
        return None
    doc.openTransaction(TITLE)
    obj = make(doc, [(o, subs) for o, subs in links.items()])
    if "Invalid" in obj.State or obj.Shape.isNull():
        # SolidWorks keeps the PropertyManager open with its message: the picks go back in the box
        doc.abortTransaction()
        Gui.Selection.clearSelection()
        _open(links)
        return None
    doc.commitTransaction()
    Gui.Selection.clearSelection()
    return obj


def open_page():
    """The command: the Planar Surface page, with edges or a sketch picked first in Bounding Entities (PM thread,
    pmrp7)."""
    import FreeCADGui as Gui
    if App.ActiveDocument is None or Gui.Control.activeDialog():
        return None
    links = picked_links()
    Gui.Selection.clearSelection()
    return _open(links)


def _open(links):
    import FreeCADGui as Gui
    doc = App.ActiveDocument
    doc.openTransaction(TITLE)
    try:
        panel = Panel(_new(doc), True)
        for o, subs in links.items():
            for sub in subs:
                panel.add(o, sub)
        panel.changed()
        Gui.Control.showDialog(panel)
    except BaseException:
        doc.abortTransaction()
        raise
    _keys_to_view()
    return panel


class Panel:
    """SolidWorks' Planar Surface page: Bounding Entities, and the surface shown as it will be made. The feature
    itself only changes to a loop that can be filled, so an unfinished loop never breaks it."""

    def __init__(self, obj, new):
        import FreeCADGui as Gui
        from PySide import QtWidgets
        from . import pmboxes, surfacefeatures
        self.obj, self.new, self.ok = obj, new, False
        obj.Proxy.setup(obj)
        surfacefeatures.begin(obj, _sketches(obj))
        self.shown = obj.ViewObject.Visibility
        self.picks = []
        for o, subs in obj.Bounding or []:
            for sub in subs or [""]:
                if (o, sub) not in self.picks:
                    self.picks.append((o, sub))
        self.form = QtWidgets.QWidget()
        self.form.setObjectName("SWPickPanel")
        self.form.setWindowTitle(BOX)
        self.form.setProperty("swstyle_pm_title", "Planar Surface")
        lay = QtWidgets.QVBoxLayout(self.form)
        lay.setContentsMargins(4, 4, 4, 4)
        self.list = QtWidgets.QListWidget()
        self.list.setObjectName("SWPickList")
        self.list.setToolTip("A closed sketch, or edges that make closed loops in one plane. "
                             "Pick one again to take it out")
        self.list.setMaximumHeight(120)
        pmboxes.mark(self.list, True)
        pmboxes.bind(self.list, self._drop, self._clear)
        lay.addWidget(self.list)
        self.message = QtWidgets.QLabel("")
        self.message.setObjectName("SWPickMessage")
        self.message.setWordWrap(True)
        lay.addWidget(self.message)
        # the group is as tall as its rows: the list box must not stretch it into the pane's spare height
        self.form.setSizePolicy(QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Maximum)
        if not new:
            self.changed()
        Gui.Selection.addObserver(self)

    # ---- the box
    def _links(self):
        links = {}
        for o, sub in self.picks:
            links.setdefault(o, []).append(sub)
        return links

    def add(self, obj, sub):
        """One pick: in, or out again when it is in the box already."""
        if obj is self.obj or not (sub.startswith("Edge") or obj.isDerivedFrom("Sketcher::SketchObject")):
            return False
        if not sub.startswith("Edge"):
            sub = ""                                # a sketch's point or axis stands for the sketch
        if obj.isDerivedFrom("Sketcher::SketchObject") and (obj, "") in self.picks:
            sub = ""                                # and so does each segment of a sketch taken as a whole
        if (obj, sub) in self.picks:
            self.picks.remove((obj, sub))
        else:
            self.picks.append((obj, sub))
        return True

    def _drop(self, row):
        if 0 <= row < len(self.picks):
            del self.picks[row]
            self.changed()

    def _clear(self):
        self.picks = []
        self.changed()

    def changed(self):
        obj = self.obj
        links = whole_sketches(self._links())
        self.picks = [(o, sub) for o, subs in links.items() for sub in subs]
        text = "" if self.picks else WHAT
        if self.picks:
            try:
                build(_edges(links.items(), obj))
            except Exception as error:
                text = str(error)
            else:
                obj.Bounding = list(links.items())
                obj.Document.recompute()
                if "Invalid" in obj.State:
                    text = obj.getStatusString()
        self.ok = not text
        if obj.ViewObject.Visibility != (self.ok and self.shown):
            obj.ViewObject.Visibility = self.ok and self.shown
        self.message.setText(text)
        self.message.setVisible(bool(text))
        self.list.clear()
        for o, sub in self.picks:
            kind = sub.lstrip("?").rstrip("0123456789")
            self.list.addItem("%s<%s>@%s" % (kind, sub.lstrip("?")[len(kind):], o.Label) if sub else o.Label)

    def addSelection(self, doc, name, sub, point):
        from . import pickguard, safe_later
        if pickguard.stale(self, self.obj) or doc != self.obj.Document.Name:
            return
        safe_later.later(0, lambda: self._picked(name, sub), self, "message")

    def _picked(self, name, sub):
        import FreeCADGui as Gui
        Gui.Selection.clearSelection()
        doc = self.obj.Document
        holder = doc.getObject(name)
        parts = sub.split(".")
        for part in parts[:-1]:
            holder = doc.getObject(part) or holder
        if holder is not None and self.add(holder, parts[-1]):
            self.changed()

    # ---- OK / Cancel
    def getStandardButtons(self):
        from PySide import QtWidgets
        return QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel

    def _close(self):
        import FreeCADGui as Gui
        try:
            Gui.Selection.removeObserver(self)
        except Exception as _fw_err:
            _fw_log("planarsurface.close", _fw_err)
        Gui.Control.closeDialog()
        try:
            if Gui.ActiveDocument.getInEdit() is not None:
                Gui.ActiveDocument.resetEdit()
        except Exception as _fw_err:
            _fw_log("planarsurface.edit", _fw_err)

    def accept(self):
        if not self.ok:
            return False
        _absorb(self.obj)
        self.obj.Document.commitTransaction()
        self._close()
        return True

    def reject(self):
        doc, name = self.obj.Document, self.obj.Name
        if not self.new:
            doc.abortTransaction()      # before the page closes: closing it ends the step and leaves an empty one in Undo
        self._close()
        doc.abortTransaction()
        if self.new and doc.getObject(name) is not None:
            doc.removeObject(name)
        doc.recompute()
        return True


def _keys_to_view():
    from PySide import QtCore
    QtCore.QTimer.singleShot(150, _view_keys)


def _view_keys():
    """Nothing to type on this page: the keyboard goes to the 3D view, so Enter is OK (SolidWorks)."""
    try:
        from PySide import QtWidgets
        from .pmtakeover import view_widget
        viewport = view_widget()
        if viewport is None:
            return
        parent = viewport.parentWidget()
        target = parent if isinstance(parent, QtWidgets.QGraphicsView) else viewport
        target.setFocus()
    except Exception as error:
        App.Console.PrintLog("FreeCAD planarsurface: view focus: %r\n" % error)
