# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks-style Hole Wizard.

SolidWorks: click Hole Wizard, set the hole on the Type tab (Hole
Specification), then the Positions tab: click the face the holes go in and
once per hole. FreeCAD's Hole wants a sketch with points or circles first.
This module does the SolidWorks order: the Type tab (holespec.py) comes first,
then a sketch opens on the picked face with the Point tool running, and when
the sketch is closed the Hole is made on it from the Type tab's choices
(FreeCAD 1.1 puts a hole on every sketch point). An empty sketch is dropped.
SolidWorks 2024: lines, splines, slots and arcs drawn in the Positions sketch are guides, and a hole
goes on each of their end points (a slot's or an arc's on its centres); see endpoint_positions.
With Mod/FreeWorks/HoleWizard SolidWorksOrder false the older order stays:
face and points first, then FreeCAD's Hole panel.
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
from PySide import QtCore

from . import holespec, sketchstart

NATIVE = "PartDesign_Hole"
SKETCH = "Sketcher::SketchObject"
MESSAGE = ("Select the flat face for the holes.\n"
           "Then click once for each hole, and exit the sketch when done.")

_pending = {}
_targets = {}  # Names can be reused before the next Positions timer fires.
_tickets = {}  # Disambiguate two visits to Positions on the same sketch.
_specs = {}    # sketch name -> the Type tab's choices (SolidWorks order)
_timer = None
_choices = {}  # Options belong to the current new sketch, never to the saved hole type.


class _Choices:
    def __init__(self):
        self.normal = True
        self.construction = False
        self.skipped = set()
        self.rows = []
        self.convert = []


def choices(sketch):
    if (_pending.get(sketch.Name) == sketch.Document.Name
            and _targets.get(sketch.Name) is sketch):
        return _choices.get(sketch.Name)
    return None


def handles(native):
    return native == NATIVE


def forget(name, sketch=None, keep_positions=False):
    """Release only the page for this sketch. Type may return to the same positions."""
    if sketch is None:
        sketch = _editing()
    if sketch is None or _targets.get(name) is not sketch:
        return
    if not keep_positions:
        sketchstart.positions(sketch, release=True)
        _start.pop(sketch.Document.Name, None)
    _tickets.pop(name, None)
    _pending.pop(name, None)
    _targets.pop(name, None)
    _specs.pop(name, None)
    _choices.pop(name, None)


def run(native):
    """Hole Wizard from the model. Returns True when handled here."""
    if native != NATIVE or App.ActiveDocument is None:
        return False
    try:
        if Gui.Control.activeDialog():
            return False
        gdoc = Gui.ActiveDocument
        if gdoc is not None and gdoc.getInEdit() is not None:
            return False
        selection = Gui.Selection.getSelectionEx()
    except Exception:
        return False
    _clicks.clear()  # no face click survives a previous wizard
    face = None
    if selection:
        entry = selection[-1]
        subs = [s for s in entry.SubElementNames if s]
        sub = subs[-1] if subs else ""
        if sub.startswith("Face") and placeable(entry.Object, sub):
            face = (entry.Object, sub)
            if entry.PickedPoints:
                note_click(entry.Object, sub, entry.PickedPoints[-1])
        elif entry.Object.TypeId == SKETCH and holespec.enabled():
            sketch = entry.Object  # SolidWorks: the Type tab, the holes on the sketch's points.
            body = sketchstart._body() or holespec._body_of(sketch)
            if body is None:
                return False
            Gui.Selection.clearSelection()
            holespec.show(body, None, start_on_face, sketch=sketch)
            return True
        elif entry.Object.TypeId == SKETCH or not holespec.enabled():
            return False  # The old order: FreeCAD's own Hole.
        # A feature picked in the tree (the last hole, say): SolidWorks opens the Type tab.
    body = sketchstart._body()
    if body is None:
        return False
    if holespec.enabled():
        Gui.Selection.clearSelection()
        holespec.show(body, face, start_on_face)
        return True
    if face is not None:
        start_on_face(*face)
        return True
    picker = sketchstart.PlanePicker(
        body, title="Hole Position", icon="FEATURES_HOLE_WIZARD",
        message=MESSAGE, planes=False, on_face=start_on_face)
    Gui.Control.showDialog(picker)
    return True


def placeable(obj, sub):
    """A face the Hole Wizard can put holes on: flat, or curved (SolidWorks places them with a 3D
    sketch on the face; here a sketch on the plane tangent to the face at its middle)."""
    if sketchstart._is_flat(obj, sub):
        return True
    try:
        face = obj.getSubObject(sub)
        return face is not None and type(face.Surface).__name__ in ("Cylinder", "Cone", "Sphere", "Toroid",
                                                                  "BSplineSurface", "SurfaceOfRevolution")
    except Exception as _fw_err:
        _fw_log("holewizard.py:116", _fw_err)
        return False


def _tangent_sketch(obj, sub):
    """A sketch on the plane tangent to a curved face at the middle of the face, its normal out of the
    face, so a Hole drilled on it goes into the face square to it."""
    face = obj.getSubObject(sub)
    u0, u1, v0, v1 = face.ParameterRange
    u, v = (u0 + u1) / 2.0, (v0 + v1) / 2.0
    point = face.valueAt(u, v)
    normal = face.normalAt(u, v)
    body = sketchstart._body()
    try:
        # the face is in the picked object's coordinates (the document's for a pick through the body or
        # its part); the sketch's placement is in the body's: a moved body or part moved the sketch off it
        up = obj.getParentGeoFeatureGroup()
        rel = body.getGlobalPlacement().inverse().multiply(up.getGlobalPlacement() if up is not None else App.Placement())
        point, normal = rel.multVec(point), rel.Rotation.multVec(normal)
    except Exception as _fw_err:
        _fw_log("holewizard.py:tangent-frame", _fw_err)
    doc = obj.Document
    sketch = body.newObject("Sketcher::SketchObject", "Sketch")
    sketch.MapMode = "Deactivated"
    sketch.Placement = App.Placement(point, App.Rotation(App.Vector(0, 0, 1), normal))
    doc.recompute()
    Gui.getDocument(doc.Name).setEdit(sketch.Name, 0)
    return sketch


_clicks = {}


def note_click(obj, sub, point):
    """Where the face was clicked: SolidWorks puts the first hole there (pkg148)."""
    _clicks.clear()
    # Selection without a 3D pick also reports (0, 0, 0). Ask for Positions in that case.
    if point is not None and App.Vector(point).Length > 0:
        _clicks[(obj.Document.Name, obj.Name, sub)] = App.Vector(point)


def take_click(obj, sub):
    return _clicks.pop((obj.Document.Name, obj.Name, sub), None)


def type_pick(body, obj, sub):
    """Consume only a point on the current body's flat support, in world coordinates."""
    point = take_click(obj, sub)
    if point is None or not sketchstart._is_flat(obj, sub) or holespec._body_of(obj) != body:
        return None
    try:
        import Part
        local = holespec._plane(body).inverse().multVec(point)
        face = obj.Shape.getElement(sub)
        # The displayed mesh and a floating point pick can differ slightly.
        if face.distToShape(Part.Vertex(local))[0] <= 1e-3:
            return point
    except Exception as error:
        _fw_log("holewizard.py:type-pick", error)
    return None


def make_at_pick(body, obj, sub, point, spec):
    """Build an editable face-attached sketch and its hole as one native undo step."""
    import Part
    doc = body.Document
    if doc != App.ActiveDocument or doc.HasPendingTransaction:
        raise ValueError("Finish the current edit before creating the hole.")
    if obj.Document != doc or holespec._body_of(obj) != body:
        raise ValueError("Select a face on the current body.")
    doc.openTransaction("Hole Wizard")
    transaction_id = holespec.HoleSpecPanel._transaction_id
    owner = transaction_id(doc)
    try:
        sketch = body.newObject(SKETCH, "Sketch")
        sketch.AttachmentSupport = [(obj, sub)]
        sketch.MapMode = "FlatFace"
        doc.recompute()
        local = holespec._plane(sketch).inverse().multVec(point)
        if abs(local.z) > 1e-3 or not sketch.isValid():
            raise ValueError("Select a point on a flat face.")
        sketch.addGeometry(Part.Point(App.Vector(local.x, local.y, 0)))
        doc.recompute()
        hole = holespec.make(sketch, spec, in_transaction=True)
        if (hole is None or not hole.isValid() or hole.Shape.isNull()
                or not body.Tip.isValid() or body.Tip.Shape.isNull()
                or body.Tip.Shape.Volume >= obj.Shape.Volume):
            raise ValueError("The hole did not cut the part. Check the size, direction and position.")
        if not owner or transaction_id(doc) != owner:
            raise ValueError("The edit changed. Check the feature before trying again.")
        doc.commitTransaction()
    except Exception:
        if owner and transaction_id(doc) == owner:
            doc.abortTransaction()
            doc.recompute()
        raise
    return hole


def _first_point(obj, sub, sketch):
    point = take_click(obj, sub)
    if point is None or sketchstart.positions(sketch) is None:
        return
    try:
        import Part
        local = sketch.getGlobalPlacement().inverse().multVec(point)
        sketch.addGeometry(Part.Point(App.Vector(local.x, local.y, 0)))
        sketch.Document.recompute()
    except Exception as error:
        App.Console.PrintLog("Hole Wizard first point: %s\n" % error)


def finish_from_type(sketch, spec, options):
    """Use the same conversion and grouped Undo as accepting the Positions tab."""
    name = sketch.Name
    _pending[name] = sketch.Document.Name
    _targets[name] = sketch
    _tickets[name] = object()
    _specs[name] = spec
    _choices[name] = options
    _watch()


def start_on_face(obj, sub, spec=None, options=None):
    doc = obj.Document
    if doc is not App.ActiveDocument or doc.getObject(obj.Name) is not obj:
        return
    existing = obj.TypeId == SKETCH and not sub
    before = set() if existing else {o.Name for o in doc.Objects if o.TypeId == SKETCH}
    if spec is not None and options is None:
        _start[doc.Name] = len(doc.UndoNames)   # pkg463: the wizard's steps from here undo as one
    Gui.Selection.clearSelection()
    if doc is not App.ActiveDocument or doc.getObject(obj.Name) is not obj:
        return
    if existing:
        # Positions with a sketch picked first: that sketch opens (its points are the holes)
        Gui.getDocument(doc.Name).setEdit(obj.Name, 0)
    elif sketchstart._is_flat(obj, sub):
        Gui.Selection.addSelection(doc.Name, obj.Name, sub)
        Gui.runCommand("PartDesign_NewSketch", 0)
    else:
        try:
            _tangent_sketch(obj, sub)
        except Exception as error:
            App.Console.PrintError("Hole Wizard: %s\n" % error)
            return
    sketch = _editing()
    if (sketch is None or doc is not App.ActiveDocument or sketch.Document is not doc
            or doc.getObject(sketch.Name) is not sketch or (existing and sketch is not obj)):
        return
    if not existing:
        made = [o for o in doc.Objects if o.TypeId == SKETCH and o.Name not in before]
        if len(made) != 1 or made[0] is not sketch:
            App.Console.PrintWarning("FreeCAD: could not identify the new hole sketch. The sketch was kept.\n")
            return
        sketchstart.remember_positions(sketch)
        _first_point(obj, sub, sketch)
    elif options is None:
        # A later use of an existing sketch cannot inherit an abandoned wizard's Cancel.
        sketchstart.positions(sketch, release=True)
    _pending[sketch.Name] = doc.Name
    _targets[sketch.Name] = sketch
    ticket = _tickets[sketch.Name] = object()
    if spec is not None:
        _specs[sketch.Name] = spec
        if sketchstart.positions(sketch) is not None and spec.get("kind") in holespec.KINDS:
            _choices[sketch.Name] = options if options is not None else _Choices()
        Gui.getMainWindow().statusBar().showMessage(
            "Hole Position: click once for each hole, then exit the sketch.", 8000)
    def start_point(name=sketch.Name):
        if _tickets.get(name) is ticket and _targets.get(name) is sketch and _editing() is sketch:
            Gui.runCommand("Sketcher_CreatePoint", 0)
    QtCore.QTimer.singleShot(300, start_point)
    _watch()
    if spec is not None:
        # SolidWorks keeps the Hole Specification PM (Positions tab, OK) in the pane meanwhile
        def page(s=sketch, sp=spec, name=sketch.Name):
            try:
                from . import holeposition
                if _tickets.get(name) is ticket and _targets.get(name) is s and _editing() is s:
                    holeposition.open_for(s, sp)
                    # hwpos-01: FreeWorks' Point tool places the holes (inference lines, model-edge snaps and their
                    # relations, as SolidWorks' Positions); the Hole Position page hosts it (HOSTS_TOOLS)
                    if _tickets.get(name) is ticket and _targets.get(name) is s and _editing() is s:
                        Gui.runCommand("FreeWorks_Point", 0)
            except Exception as error:
                App.Console.PrintWarning("FreeCAD: Hole Position page: %s\n" % error)
        QtCore.QTimer.singleShot(500, page)


_start = {}     # pkg463: document name -> undo depth when the Hole Wizard's position sketch started
_groups = {}    # document name -> {"hole", "extra", "state"}: the last Hole Wizard and its sketch steps


def _one_step(doc, hole, extra):
    """SolidWorks: one Undo takes the whole Hole Wizard back (the hole and its position sketch), one Redo
    puts it all back. FreeCAD keeps the sketch's steps (new sketch, points, constraints) beneath the
    Hole Wizard step; an Undo of the Hole Wizard step takes them back too."""
    if extra <= 0 or not doc.UndoNames or doc.UndoNames[0] != "Hole Wizard":
        _groups.pop(doc.Name, None)
        return
    _groups[doc.Name] = {"hole": hole.Name, "extra": extra, "state": "done"}
    if not _observer:
        _observer.append(_UndoWatch())
        App.addDocumentObserver(_observer[0])


_observer = []
_busy = []


def _queue_steps(doc, group, kind):
    # A new edit or another undo may arrive before the event loop runs.
    # Never apply the remainder of a group to a different history.
    name = doc.Name
    undo, redo = list(doc.UndoNames), list(doc.RedoNames)
    group["state"] = "pending"
    QtCore.QTimer.singleShot(0, lambda: _steps(doc, name, group, kind, undo, redo))


def _steps(doc, name, group, kind, undo, redo):
    if _groups.get(name) is not group:
        return
    _busy.append(1)
    try:
        source, target = (undo, redo) if kind == "undo" else (redo, undo)
        for _i in range(group["extra"]):
            if (not source or App.listDocuments().get(name) is not doc
                    or doc.HasPendingTransaction or list(doc.UndoNames) != undo
                    or list(doc.RedoNames) != redo or _groups.get(name) is not group):
                return
            doc.undo() if kind == "undo" else doc.redo()
            target.insert(0, source.pop(0))
        group["state"] = "undone" if kind == "undo" else "done"
    except Exception as _fw_err:
        _fw_log("holewizard.py:one-step", _fw_err)
    finally:
        _busy.pop()
        if group["state"] == "pending" and _groups.get(name) is group:
            _groups.pop(name, None)
    try:
        doc.recompute()
    except Exception as _fw_err:
        _fw_log("holewizard.py:one-step-recompute", _fw_err)


class _UndoWatch:
    def slotUndoDocument(self, doc):
        g = _groups.get(doc.Name)
        if _busy or g is None or g["state"] != "done":
            return
        if not doc.RedoNames or doc.RedoNames[0] != "Hole Wizard" or doc.getObject(g["hole"]) is not None:
            _groups.pop(doc.Name, None)     # another step was undone: the group is gone
            return
        _queue_steps(doc, g, "undo")

    def slotRedoDocument(self, doc):
        g = _groups.get(doc.Name)
        if _busy or g is None or g["state"] != "undone":
            return
        _queue_steps(doc, g, "redo")

    def slotDeletedDocument(self, doc):
        _groups.pop(doc.Name, None)
        _start.pop(doc.Name, None)


def _editing():
    try:
        gdoc = Gui.ActiveDocument
        edit = gdoc.getInEdit() if gdoc is not None else None
        if edit is not None and editobj.type_id(edit) == SKETCH:
            return editobj.of(edit)
    except Exception as _fw_err:
        _fw_log("holewizard.py:204", _fw_err)
    return None


def _watch():
    global _timer
    if _timer is None:
        _timer = QtCore.QTimer()
        _timer.setInterval(250)
        _timer.timeout.connect(_tick)
    _timer.start()


def _tick():
    if not _pending:
        _timer.stop()
        return
    editing = _editing()
    for name in list(_pending):
        target = _targets.get(name)
        if target is not None and target is editing:
            continue
        doc_name = _pending.pop(name)
        doc = App.listDocuments().get(doc_name)
        _targets.pop(name, None)
        _tickets.pop(name, None)
        spec = _specs.pop(name, None)
        options = _choices.pop(name, None)
        sketch = doc.getObject(name) if doc is not None else None
        if (sketch is None or sketch is not target or doc != App.ActiveDocument
                or editing is not None or doc.HasPendingTransaction):
            sketchstart.positions(target, release=True)
            _start.pop(doc_name, None)
            continue
        entry = sketchstart.positions(sketch, release=True)
        if not sketch.Geometry:
            if entry is not None:
                sketchstart.discard(entry[1])
            _start.pop(doc_name, None)
            continue
        own = entry is not None
        if own and spec is not None:
            if options is not None and not _position_plan(sketch, options=options)[0]:
                App.Console.PrintWarning("No hole positions selected. The sketch was kept.\n")
                _start.pop(doc.Name, None)
                continue
            endpoint_positions(sketch, options=options)
        try:
            if Gui.Control.activeDialog():
                continue  # Something else opened on the sketch already.
        except Exception as _fw_err:
            _fw_log("holewizard.py:244", _fw_err)
        if spec is not None:
            hole = holespec.make(sketch, spec)
            base = _start.pop(doc.Name, None)
            if hole is not None and base is not None:
                _one_step(doc, hole, len(doc.UndoNames) - 1 - base)
            if hole is not None:
                Gui.Selection.clearSelection()
            continue
        Gui.Selection.clearSelection()
        Gui.Selection.addSelection(sketch)
        QtCore.QTimer.singleShot(0, lambda: Gui.runCommand(NATIVE, 0))


class _Nearby:
    """Small sketches scan directly. Large ones test distances only in nearby cells."""

    def __init__(self, source, tol, expected):
        self.tol = tol
        self.cells = None
        if expected > 24 and tol > 0:
            self.cells = {}
            self.scale = 0.5 / tol
            self.points = []
            for p in source:
                self.add(p)
        else:
            self.points = list(source)

    def key(self, p):
        from math import floor
        return floor(p.x * self.scale), floor(p.y * self.scale)

    def add(self, p):
        if self.cells is None:
            self.points.append(p)
        else:
            self.cells.setdefault(self.key(p), []).append(p)

    def contains(self, p):
        if self.cells is None:
            return any((p - q).Length < self.tol for q in self.points)
        x, y = self.key(p)
        for i in (x, x - 1, x + 1):
            for j in (y, y - 1, y + 1):
                for q in self.cells.get((i, j), ()):
                    if (p - q).Length < self.tol:
                        return True
        return False


def _position_plan(sketch, tol=1e-6, options=None):
    """Read the same centers for the live preview and for conversion on sketch exit."""
    import Part
    geos = list(sketch.Geometry)
    taken, direct, arcs, curves, guides = [], [], [], [], []
    normal = options is None or options.normal
    construction = options is not None and options.construction
    for i, g in enumerate(geos):
        auxiliary = sketch.getConstruction(i)
        enabled = construction if auxiliary else normal
        if isinstance(g, (Part.Point, Part.Circle)):
            p = App.Vector(g.X, g.Y, 0) if isinstance(g, Part.Point) else App.Vector(g.Center)
            direct.append((p, i, auxiliary, enabled))
            if enabled:
                taken.append(p)
        elif isinstance(g, Part.ArcOfCircle):
            if enabled:
                arcs.append(i)
            if not auxiliary:
                guides.append(i)
        elif hasattr(g, "StartPoint") and hasattr(g, "EndPoint"):
            if enabled:
                curves.append(i)
            if not auxiliary:
                guides.append(i)
    arc_ends = []
    for i in arcs:
        arc_ends += [App.Vector(geos[i].StartPoint), App.Vector(geos[i].EndPoint)]
    wanted = [(App.Vector(geos[i].Center), i, 3) for i in arcs]
    ends = _Nearby(arc_ends, tol, len(arc_ends)) if curves and arcs else None
    for i in curves:
        for pos, p in ((1, App.Vector(geos[i].StartPoint)), (2, App.Vector(geos[i].EndPoint))):
            if ends is not None and ends.contains(p):
                continue            # a slot's side meets its end arc there: the arc's centre drills
            wanted.append((p, i, pos))
    additions = []
    used = _Nearby(taken, tol, len(taken) + len(wanted)) if wanted else None
    for p, guide, pos in wanted:
        if used.contains(p):
            continue
        used.add(p)
        taken.append(p)
        additions.append((p, guide, pos))
    if options is None:
        return taken, additions, guides, geos
    # Key by geometry ID and end number, so edits to the driving dimensions
    # retain the same skipped instances. Deduplicate before applying skips.
    positions, included, rows, convert = [], [], [], []
    def keep(p, i, pos):
        key = (sketch.getGeometryId(i), pos)
        rows.append((key, p))
        if key in options.skipped:
            return False
        positions.append(p)
        return True
    for p, i, auxiliary, enabled in direct:
        drill = enabled and keep(p, i, 0)
        if auxiliary == drill:
            convert.append((i, not drill))
    for p, i, pos in additions:
        if keep(p, i, pos):
            included.append((p, i, pos))
    options.rows, options.convert = rows, convert
    return positions, included, guides, geos


def endpoint_positions(sketch, tol=1e-6, options=None):
    """SolidWorks 2024's Hole Wizard positions from sketch geometry: each line, spline or open
    curve drawn in the Positions sketch puts a hole on its end points, each arc (a slot's ends
    too) on its centre, and the curve itself turns to construction so only the points drill.
    Circles and points stay holes as they are. Returns the number of points added."""
    import Part, Sketcher
    _, additions, guides, geos = _position_plan(sketch, tol, options)
    if options is not None:
        for i, auxiliary in options.convert:
            sketch.setConstruction(i, auxiliary)
    for i in guides:
        try:
            sketch.setConstruction(i, True)
        except Exception:
            try:
                sketch.toggleConstruction(i)
            except Exception as _fw_err:
                _fw_log("holewizard.py:298", _fw_err)
    links = []
    # Set the guides first, while the sketch is small. Insert all new
    # centers in one geometry update and link the returned indices.
    points = [Part.Point(App.Vector(p.x, p.y, 0)) for p, _, _ in additions]
    indices = sketch.addGeometry(points) if points else ()
    for point, (_, guide, pos) in zip(indices, additions):
        # Keep the generated point on its source when the guide dimensions change.
        # Existing independent points are left alone, including coincident ones.
        if isinstance(geos[guide], (Part.LineSegment, Part.ArcOfCircle)):
            links.append(Sketcher.Constraint("Coincident", point, 1, guide, pos))
    if links:
        sketch.addConstraint(links)
    if guides or (options is not None and options.convert):
        sketch.Document.recompute()
    return len(additions)
