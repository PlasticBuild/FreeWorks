# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks field layout on FreeCAD's feature panels.

FreeCAD's own widgets stay and do the work; the ones laid out differently from SolidWorks are
hidden and a SolidWorks-shaped control drives them:

- Extrude / Cut: SolidWorks' End Condition list (Mid Plane, Through All - Both, Up To Vertex,
  Offset From Surface are FreeCAD modes plus sides or an offset), and Direction 2 is a check box
  under Direction 1 (FreeCAD: a separate One sided / Two sided / Symmetric "Mode" list).
- Shell: SolidWorks' Parameters box: thickness first, the Faces to Remove list, "Shell outward"
  (FreeCAD: "Make thickness inwards", the opposite way round) and "Show preview" (FreeCAD's
  "Show final result" from its separate Preview box, which is hidden). FreeCAD's Mode, Join type
  and Intersection have no SolidWorks counterpart; they are hidden while they hold the defaults
  (Skin, Arc, off), which is what SolidWorks does.

install(view) is idempotent; propertymanager calls it on every refresh of the panel.
"""
from . import bossthrough, editobj, nextside2, otherbody, throughboth

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

from PySide import QtCore, QtWidgets

DONE = "swstyle_pmfields"
MID_PLANE = "Mid Plane"
ONE, TWO, SYMMETRIC = 0, 1, 2     # FreeCAD's sidesMode entries


def _alive(widget):
    try:
        widget.objectName()
        return True
    except RuntimeError:
        return False


def _forget(item):
    """Drop a QLayoutItem wrapper at once: a stale one aliases later Qt objects
    (random 'QLayoutItem has no attribute' errors in event filters)."""
    if item is None or isinstance(item, QtWidgets.QLayout):
        return      # a QLayout is its own QLayoutItem: invalidating it kills the layout
    try:
        try:
            import shiboken6 as shiboken
        except ImportError:
            import shiboken2 as shiboken
        shiboken.invalidate(item)
    except Exception as _fw_err:
        _fw_log("pmfields.py:57", _fw_err)


def purge_stale(root, deep=False):
    """Drop stale layout-item wrappers that alias widgets under root: a QWidgetItem or QLayoutItem
    wrapper left alive after Qt deleted its item is handed back by findChildren for a new widget at
    the same address, and every dressing that reads it fails ('QLayoutItem' object has no attribute
    'parentWidget'), leaving FreeCAD's bare page.
    deep (after a dressing already failed on one): also drop every layout-item wrapper that Qt owns.
    The stale one can come back from layout() or buttons() as well, where findChildren never sees it
    (deadfix050f: a long session left Extrude, Plane and Linear Pattern pages undressed)."""
    if deep:
        purge_layout_items()
    for _ in range(3):
        try:
            found = root.findChildren(QtCore.QObject)
        except RuntimeError:
            return
        stale = [w for w in found if not isinstance(w, QtCore.QObject)]
        if not stale:
            return
        for w in stale:
            _forget(w)
        del stale, found


def purge_layout_items():
    """Invalidate the Python wrappers of the layout items Qt owns (QWidgetItem, QSpacerItem, plain
    QLayoutItem; never a QLayout). Qt deletes such an item without telling PySide, and the dead wrapper
    is then handed back for whatever Qt object is made next at that address. Dropping a wrapper does not
    touch its item: asking Qt again gives a fresh one. Returns how many were dropped."""
    try:
        try:
            import shiboken6 as shiboken
        except ImportError:
            import shiboken2 as shiboken
        every = shiboken.getAllValidWrappers()
    except Exception as _fw_err:
        _fw_log("pmfields.py:purge_layout_items", _fw_err)
        return 0
    dropped = 0
    for w in every:
        try:
            if isinstance(w, QtWidgets.QLayoutItem) and not isinstance(w, QtCore.QObject) \
                    and not shiboken.ownedByPython(w):
                shiboken.invalidate(w)
                dropped += 1
        except Exception as _fw_err:
            _fw_log("pmfields.py:purge_layout_items", _fw_err)
    del every
    return dropped


def sub_layout(layout, i):
    """layout.itemAt(i).layout() without keeping the item wrapper."""
    item = layout.itemAt(i)
    if item is None:
        return None
    found = item.layout()
    if found is not None and not isinstance(found, QtWidgets.QLayout):
        _forget(found)              # a stale wrapper: ask again for a fresh one
        found = item.layout()
        if not isinstance(found, QtWidgets.QLayout):
            found = None
    if found is None:
        _forget(item)
    del item
    return found


def sub_widget(layout, i):
    """layout.itemAt(i).widget() without keeping the item wrapper."""
    item = layout.itemAt(i)
    if item is None:
        return None
    found = item.widget()
    if found is not None and not isinstance(found, QtWidgets.QWidget):
        _forget(found)
        found = item.widget()
        if not isinstance(found, QtWidgets.QWidget):
            found = None
    _forget(item)
    del item
    return found


def cell_widget(grid, r, c):
    """grid.itemAtPosition(r, c).widget() without keeping the item wrapper."""
    item = grid.itemAtPosition(r, c)
    if item is None:
        return None
    found = item.widget()
    _forget(item)
    del item
    return found


def take_item(layout, i):
    """layout.takeAt(i) as (widget, layout, spacer): the item wrapper is dropped."""
    item = layout.takeAt(i)
    if item is None:
        return None, None, None
    w, l, sp = item.widget(), item.layout(), item.spacerItem()
    if l is None:
        _forget(item)
    del item
    return w, l, sp


def take_grid_rows(grid, keep):
    """Take every cell of grid whose row keep(r) is False, as (widget, layout, r, c, rs, cs)."""
    taken = []
    for i in reversed(range(grid.count())):
        r, c, rs, cs = grid.getItemPosition(i)
        if keep(r):
            continue
        w, l, _sp = take_item(grid, i)
        taken.append((w, l, r, c, rs, cs))
    return taken


def put_grid_rows(grid, taken, shift=1):
    for w, l, r, c, rs, cs in taken:
        if w is not None:
            grid.addWidget(w, r + shift, c, rs, cs)
        elif l is not None:
            grid.addLayout(l, r + shift, c, rs, cs)
    del taken[:]


def _holder(layout, widget):
    """The layout, nested anywhere under layout, that holds widget itself."""
    if layout is None or not isinstance(layout, QtWidgets.QLayout):
        return None
    if layout.indexOf(widget) >= 0:
        return layout
    for i in range(layout.count()):
        found = _holder(sub_layout(layout, i), widget)
        if found is not None:
            return found
    return None


def _grid_cell(grid, widget):
    index = grid.indexOf(widget)
    if index < 0:
        return None
    return grid.getItemPosition(index)


def _layout_holding(grid, widget):
    for i in range(grid.count()):
        layout = sub_layout(grid, i)
        if layout is not None and layout.indexOf(widget) >= 0:
            return layout
    return None


# SolidWorks' End Condition lists (video study pass 2): on a part, and for the first feature
CUT_ITEMS = ["Blind", "Through All", "Through All - Both", "Up To Next", "Up To Vertex", "Up To Surface",
             "Offset From Surface", "Up To Body", MID_PLANE]
BOSS_ITEMS = CUT_ITEMS
FIRST_ITEMS = ["Blind", "Up To Vertex", "Up To Surface", "Offset From Surface", "Up To Body", MID_PLANE]
# FreeCAD's own mode for each (its list as the look words it)
ENGLISH_MODES = ("Blind", "Through All", "Up To Next", "Up To Surface", "Up To Body")


def native_name(combo, index=None, last="Up To Body"):
    """FreeCAD's Type list entry as its English name in any UI language: the list keeps one order
    (Blind, Through All, Up To Next, Up To Surface, then Up To Body, or Two Directions for a revolve)."""
    i = combo.currentIndex() if index is None else index
    if i < 0 or i >= combo.count():
        return ""
    text = combo.itemText(i)
    names = ENGLISH_MODES[:4] + (last,)
    if i >= len(names) or any(combo.itemText(k) in names for k in range(combo.count())):
        return text      # an English list (or an entry past the known ones): as it stands
    return names[i]


def native_index(combo, name, last="Up To Body"):
    """The entry of FreeCAD's Type list that has this English name, in any UI language."""
    names = ENGLISH_MODES[:4] + (last,)
    for i in range(combo.count()):
        if combo.itemText(i) == name:
            return i
    if any(combo.itemText(k) in names for k in range(combo.count())):
        return -1
    if name in names and names.index(name) < combo.count():
        return names.index(name)
    return -1


FREECAD_MODE = {"Blind": "Blind", "Through All": "Through All", "Through All - Both": "Through All",
                "Up To Next": "Up To Next", "Up To Vertex": "Up To Surface", "Up To Surface": "Up To Surface",
                "Offset From Surface": "Up To Surface", "Up To Body": "Up To Body", MID_PLANE: "Blind"}
VERTEX_PLANE = "SWStyle_VertexPlane"


def _edited():
    try:
        import FreeCADGui as Gui
        vp = Gui.ActiveDocument.getInEdit() if Gui.ActiveDocument is not None else None
        return editobj.of(vp) if vp is not None else None
    except Exception:
        return None


def _vertex_plane(obj, prop="UpToFace"):
    """The hidden plane through a vertex that an Up To Vertex extrude goes up to, if any."""
    ref = getattr(obj, prop, None)
    if ref and ref[0] is not None and ref[0].Name.startswith(VERTEX_PLANE):
        return ref[0]
    return None


def _own_plane(fields):
    """The vertex plane these fields made and whose vertex was taken out of the box again: the next vertex uses it."""
    plane = fields.vertex_plane
    try:
        return plane if plane is not None and plane.Document is not None else None
    except ReferenceError:
        return None


def _drop_vertex_plane(obj, plane):
    """A vertex plane the extrude no longer goes up to is taken out of the tree (ChatGPT EX6-T1:
    "Up To Vertex plane" stayed after Blind was chosen)."""
    try:
        if plane is None or plane.Document is None:
            return
        for prop in ("UpToFace", "UpToFace2"):
            ref = getattr(obj, prop, None)
            if ref and ref[0] is plane:
                return
        users = [o for o in plane.InList if o.TypeId != "PartDesign::Body"]
        if users:
            return
        doc = plane.Document
        body = plane.getParentGeoFeatureGroup() if hasattr(plane, "getParentGeoFeatureGroup") else None
        if body is not None:
            body.removeObject(plane)
        doc.removeObject(plane.Name)
    except Exception as _fw_err:
        _fw_log("pmfields.py:202", _fw_err)


SKETCH_AXES = ("N_Axis", "V_Axis", "H_Axis")


def repair_axis(obj):
    """A direction reference to the profile's own axis (N_Axis, V_Axis, H_Axis) must name the
    profile object itself: FreeCAD reads those names only on the profile and fails on any other
    object with "Invalid shape name N_Axis" (ChatGPT 2B02: a cut on Selected Contours kept its
    sketch as the reference and broke when the base was edited). True when changed."""
    try:
        axis = getattr(obj, "ReferenceAxis", None)
        profile = getattr(obj, "Profile", None)
        if not axis or not axis[1] or not profile:
            return False
        sub = axis[1][0]
        if not (sub in SKETCH_AXES or (sub.startswith("Axis") and sub[4:].isdigit())):
            return False
        target = profile[0]
        if axis[0] is target or target is None:
            return False
        if target.isDerivedFrom("Part::Part2DObject"):
            obj.ReferenceAxis = (target, list(axis[1]))
        else:
            obj.ReferenceAxis = None
        return True
    except Exception:
        return False


def _follow_profile(obj):
    """OK in FreeCAD's panel writes the direction list made when the panel opened, so an extrude on
    its thin or Selected Contours profile names the sketch behind it again and fails at the next
    rebuild (26.3: "Cannot transform null shape"). Put right before the rebuild, files saved so too."""
    if obj.TypeId not in ("PartDesign::Pad", "PartDesign::Pocket"):
        return
    axis = getattr(obj, "ReferenceAxis", None)
    profile = getattr(obj, "Profile", None)
    if not axis or not axis[1] or axis[1][0] not in SKETCH_AXES or not profile or profile[0] is None:
        return
    if axis[0] != profile[0] and axis[0] == getattr(profile[0], "Sketch", None):
        repair_axis(obj)


class _AxisKeeper:
    """Keeps repair_axis() true. On OK, FreeCAD's panel writes the sketch the page opened with as the direction's
    reference, also when Flip side to cut, Thin Feature or Selected Contours gave the extrude another profile since.
    FreeCAD 26.3 keeps the solid, but the next rebuild fails ("Cannot transform null shape"): after a Redo, an edit
    earlier in the tree, or reopening the file."""
    TYPES = ("PartDesign::Pad", "PartDesign::Pocket")

    def slotChangedObject(self, obj, prop):
        if prop != "ReferenceAxis":
            return
        try:
            doc = obj.Document
            if doc.Restoring or doc.Transacting:
                return
            from . import spareprofile
            if not spareprofile.follow(obj) and obj.TypeId in self.TYPES:
                repair_axis(obj)
        except Exception as _fw_err:
            _fw_log("pmfields.py:axis keeper", _fw_err)

    def slotBeforeRecomputeDocument(self, doc):
        """Parts saved with the wrong reference on a flipped cut (_follow_profile does Thin Feature and Selected Contours)."""
        try:
            from . import flipside
            for obj in doc.findObjects("PartDesign::Pocket"):
                profile = getattr(obj, "Profile", None)
                if profile and profile[0] is not None and flipside.PROP in profile[0].PropertiesList:
                    repair_axis(obj)
        except Exception as _fw_err:
            _fw_log("pmfields.py:axis keeper", _fw_err)


def reattach_sketch(sketch):
    """A sketch on a face that is gone after its feature changed shape (AttachEngine "subshape
    not found Pad.?Face6", ChatGPT 2A03) is put back on the face now in the same plane: the
    flat face of the same object whose plane is the sketch's last one, nearest its old place.
    True when reattached."""
    try:
        import FreeCAD as App
        support = sketch.AttachmentSupport
        if not support:
            return False
        obj, subs = support[0]
        sub = (subs[0] if subs else "").lstrip("?")     # FreeCAD marks a lost name "?Face6"
        if obj is None or not sub.startswith("Face"):
            return False
        place = sketch.Placement
        normal = place.Rotation.multVec(App.Vector(0, 0, 1))
        origin = place.Base
        best, best_d = None, None
        for i, face in enumerate(obj.Shape.Faces, 1):
            try:
                if type(face.Surface).__name__ != "Plane":
                    continue
                n = face.normalAt(0, 0)
                if abs(abs(n.dot(normal)) - 1.0) > 1e-6:
                    continue
                c = face.CenterOfMass
                if abs((c - origin).dot(normal)) > 1e-6:
                    continue
                d = (c - origin).Length
                if best is None or d < best_d:
                    best, best_d = "Face%d" % i, d
            except Exception:
                continue
        if best is None or best == sub:
            return False
        sketch.AttachmentSupport = [(obj, best)]
        return True
    except Exception:
        return False


# --------------------------------------------------------------------------- Up To Next
# FreeCAD's "To first" aims one line from the profile's centre of mass: a ring round a hole (a pin
# boss over its pin hole) aims down the empty hole and fails ("No faces found in this direction").
# SolidWorks' Up To Next stops at the next face the profile meets. Such an extrude goes up to that
# face (FreeCAD "Up to face"), marked SWUpToNext so the PM still shows Up To Next and the face is
# found again whenever the part before it changes.
UP_TO_NEXT = "SWUpToNext"


def _profile_faces(obj):
    import Part
    prof = getattr(obj, "Profile", None)
    src = prof[0] if isinstance(prof, (list, tuple)) else prof
    if src is None or src.Shape.isNull():
        return []
    if src.Shape.Faces:
        return list(src.Shape.Faces)
    wires = [w for w in src.Shape.Wires if w.isClosed()]
    try:
        return list(Part.makeFace(wires, "Part::FaceMakerBullseye").Faces) if wires else []
    except Exception:
        return []


def _direction(obj, faces):
    import FreeCAD as App
    if getattr(obj, "UseCustomVector", False):
        d = App.Vector(obj.Direction)
    else:
        d = faces[0].normalAt(*faces[0].Surface.parameter(faces[0].CenterOfMass)) if faces else App.Vector(0, 0, 1)
        prof = getattr(obj, "Profile", None)
        src = prof[0] if isinstance(prof, (list, tuple)) else prof
        try:
            d = src.getGlobalPlacement().Rotation.multVec(App.Vector(0, 0, 1))
        except Exception as _fw_err:
            _fw_log("pmfields.py:309", _fw_err)
        if "Pocket" in obj.TypeId:
            d = d * -1
    if getattr(obj, "Reversed", False):
        d = d * -1
    return d.normalize() if d.Length > 1e-12 else None


def _hits(obj, back=False):
    """[(point, direction, distance, "Face<n>")]: where each sample of the profile first meets the
    part before obj along the extrude (back: along its Direction 2); [] when it meets nothing."""
    import Part
    base = getattr(obj, "BaseFeature", None)
    if base is None or base.Shape.isNull():
        return []
    faces = _profile_faces(obj)
    d = _direction(obj, faces)
    if not faces or d is None:
        return []
    if back:
        d = d * -1
    shape = base.Shape
    reach = shape.BoundBox.DiagonalLength * 2 + 1
    out = []
    for f in faces:
        u0, u1, v0, v1 = f.ParameterRange
        for i in range(7):
            for j in range(7):
                p = f.valueAt(u0 + (u1 - u0) * (i + 0.5) / 7, v0 + (v1 - v0) * (j + 0.5) / 7)
                if not f.isInside(p, 1e-7, False):
                    continue
                ray = Part.makeLine(p + d * 1e-4, p + d * reach)
                best = None
                for k, g in enumerate(shape.Faces):
                    if not ray.BoundBox.intersect(g.BoundBox):
                        continue
                    try:
                        dist, pairs, _ = ray.distToShape(g)
                    except Exception:
                        continue
                    if dist > 1e-6:
                        continue
                    along = min((q[0] - p).dot(d) for q in pairs)
                    if along > 1e-4 and (best is None or along < best[0] - 1e-7):
                        best = (along, "Face%d" % (k + 1))
                if best is not None:
                    out.append((p, d, best[0], best[1]))
    return out


def next_face(obj, back=False):
    """The face of the part before obj that its profile meets first along the extrude ("Face<n>"), or None."""
    hits = _hits(obj, back)
    return min(hits, key=lambda h: h[2])[3] if hits else None


def next_depth(obj, back=False):
    """A Blind depth that ends the extrude Up To Next: as far as the farthest first meeting, when what
    lies past the nearer meetings up to that depth is all the part's own material (a boss) or all
    empty (a cut), so the result is the same; else None."""
    hits = _hits(obj, back)
    if not hits:
        return None
    depth = max(h[2] for h in hits)
    shape = obj.BaseFeature.Shape
    cut = "Pocket" in obj.TypeId
    for p, d, along, _ in hits:
        if depth - along < 1e-6:
            continue
        for k in (1, 2, 3):
            q = p + d * (along + (depth - along) * k / 4.0)
            if shape.isInside(q, 1e-6, True) == cut:
                return None
    return depth


def is_up_to_next(obj):
    return obj is not None and bool(getattr(obj, UP_TO_NEXT, False))


def mark_up_to_next(obj, on):
    if on and UP_TO_NEXT not in obj.PropertiesList:
        obj.addProperty("App::PropertyBool", UP_TO_NEXT, "FreeCAD", "Up To Next, done as a depth or Up To Face")
        obj.setPropertyStatus(UP_TO_NEXT, "Hidden")
    if UP_TO_NEXT in obj.PropertiesList:
        setattr(obj, UP_TO_NEXT, bool(on))


def _set_next(obj):
    """Up To Next for the part as it is now: a Blind depth when that gives the same solid, else up to
    the first face met. True when obj changed."""
    from . import weldnext
    new = weldnext.update(obj)          # a structural member comes before the solid
    if new is not None:
        return new
    depth = next_depth(obj)
    if depth is not None:
        if obj.Type == "Length" and abs(float(obj.Length) - depth) < 1e-6:
            return False
        obj.Type = "Length"
        obj.Length = depth
        return True
    face = next_face(obj)
    if face is None:
        return False
    ref = obj.UpToFace
    if obj.Type == "UpToFace" and ref and ref[0] is obj.BaseFeature and list(ref[1]) == [face]:
        return False
    obj.Type = "UpToFace"
    obj.UpToFace = (obj.BaseFeature, [face])
    return True


def up_to_next(obj):
    """Make obj go Up To Next the SolidWorks way when FreeCAD's "To first" finds nothing. True when changed."""
    from . import weldnext
    if not _hits(obj) and not (weldnext.may_end(obj) and weldnext.find(obj)):
        return False
    _set_next(obj)
    mark_up_to_next(obj, True)
    return True


def _follow_next(obj):
    """An Up To Next done another way: again for the part as it is now. True when changed."""
    if obj.Type not in ("Length", "UpToFace"):
        mark_up_to_next(obj, False)      # another End Condition was picked
        return False
    return _set_next(obj)


class _AxisWatch:
    """Repairs after a failed recompute: an extrude with a stale profile-axis reference (files
    saved with one) and a sketch whose face is gone, then recomputes again. FreeCAD reports a
    failed object only through the document's recompute, so the document is scanned then."""

    def slotBeforeRecomputeDocument(self, doc):
        # Run in the owning recompute. Never queue writes to a later transaction.
        for obj in doc.Objects:
            try:
                _follow_profile(obj)
            except Exception as err:
                _fw_log("pmfields.py:direction update", err)
            try:
                _follow_distance(obj)
            except Exception as err:
                _fw_log("pmfields.py:offset update", err)

    def slotRecomputedObject(self, obj):
        # The target face or the profile has just been rebuilt and the extrude comes next in the same
        # rebuild: convert its distance now, or it would stop at the old face angle until another rebuild.
        for user in obj.InList:
            if user.TypeId in ("PartDesign::Pad", "PartDesign::Pocket"):
                try:
                    _follow_distance(user)
                except Exception as err:
                    _fw_log("pmfields.py:offset follow", err)

    def slotRecomputedDocument(self, doc):
        try:
            fixed = []
            from . import rollbackhold, weldnext
            if doc.Name in rollbackhold.building:
                return      # an extrude tried while the tree is built from a file: not the user's, and the search takes seconds
            for o in doc.Objects:
                if "Invalid" not in o.State:
                    continue
                status = o.getStatusString()
                if o.TypeId.startswith(("PartDesign::Pad", "PartDesign::Pocket")) and "Invalid shape name" in status:
                    if repair_axis(o):
                        fixed.append(o)
                elif o.TypeId.startswith(("PartDesign::Pad", "PartDesign::Pocket")) and \
                        "No faces found in this direction" in status and getattr(o, "Type", "") == "UpToFirst":
                    if _edited() is o:
                        self._later(doc)            # the PM owns the fields: once it has closed
                    elif up_to_next(o):
                        fixed.append(o)
                elif is_up_to_next(o) and o.Type == "UpToFace":
                    depth = next_depth(o)          # up to the face failed (faces lying on each other)
                    if depth is not None:
                        o.Type = "Length"
                        o.Length = depth
                        fixed.append(o)
                elif o.TypeId == "Sketcher::SketchObject" and "subshape not found" in status:
                    if reattach_sketch(o):
                        fixed.append(o)
            for o in doc.Objects:
                if is_up_to_next(o) and "Invalid" not in o.State and o not in fixed and not weldnext.waits(o):
                    if _follow_next(o):
                        fixed.append(o)
            if fixed:
                def again():
                    for o in fixed:
                        o.touch()
                    doc.recompute()
                QtCore.QTimer.singleShot(0, again)
        except Exception as _fw_err:
            _fw_log("pmfields.py:474", _fw_err)

    def _later(self, doc, tries=0):
        name = doc.Name

        def look():
            try:
                import FreeCAD as App
                d = App.getDocument(name)
            except Exception:
                return
            if any(_edited() is o for o in d.Objects if getattr(o, "Type", "") == "UpToFirst" and "Invalid" in o.State):
                if tries < 120:
                    self._later(d, tries + 1)
                return
            self.slotRecomputedDocument(d)
        QtCore.QTimer.singleShot(500, look)


_axis_watch = []


def watch_axes():
    if _axis_watch:
        return
    try:
        import FreeCAD as App
        for watcher in (_AxisKeeper(), _AxisWatch()):
            App.addDocumentObserver(watcher)
            _axis_watch.append(watcher)
    except Exception as _fw_err:
        _fw_log("pmfields.py:505", _fw_err)


class ExtrudeFields(QtCore.QObject):
    def __init__(self, owner, sides, mode, side2_label):
        super().__init__(owner)
        self.sides = sides
        self.mode = mode
        self.obj = _edited()
        self.cut = self.obj is not None and "Pocket" in self.obj.TypeId
        self.first = self.obj is not None and getattr(self.obj, "BaseFeature", None) is None
        self.choice = None            # the SolidWorks item picked, where FreeCAD cannot tell them apart
        self.watching = False
        try:
            # the Face/Plane box takes faces: a click by a face's edge stays on the face
            from . import facehover
            facehover.faces_only(self, lambda me: bool(getattr(me, "face_active", False)) and me.face_box is not None and _alive(me.face_box)
                                 and me.current() in ("Up To Surface", "Offset From Surface"))
        except Exception as _fw_err:
            _fw_log("pmfields.py:524", _fw_err)
        self.vertex_plane = _vertex_plane(self.obj) if self.obj is not None else None
        self.both = self.cut and throughboth.is_on(self.obj)        # Through All - Both, stored as two directions
        self.depths_were = {}
        self.was_symmetric = self.cut and throughboth.symmetric(self.obj)
        self.mode2_was = 0
        if self.obj is not None:
            repair_axis(self.obj)
        panel = mode.parentWidget()
        grid = _holder(panel.layout(), mode)
        self.end = QtWidgets.QComboBox(panel)
        self.end.setObjectName("SWStyle_EndCondition")
        row, column, _, _ = _grid_cell(grid, mode)
        grid.addWidget(self.end, row, column)
        mode.hide()
        self.end.setSizePolicy(mode.sizePolicy())
        for widget in (sides, panel.findChild(QtWidgets.QLabel, "sidesLabel")):
            if widget is not None:
                widget.hide()
                widget.setMaximumHeight(0)
        self.second = QtWidgets.QCheckBox("Direction 2", panel)
        self.second.setObjectName("SWStyle_Direction2")
        holder = _holder(grid, side2_label) if side2_label is not None else None
        if holder is not None:
            holder.insertWidget(0, self.second)
            side2_label.setMaximumWidth(0)
        else:
            grid.addWidget(self.second, grid.rowCount(), 0, 1, 2)
        view = panel.window()
        self.mode2 = view.findChild(QtWidgets.QComboBox, "changeMode2")
        self.offset = view.findChild(QtWidgets.QAbstractSpinBox, "offsetEdit")
        self.offset_label = view.findChild(QtWidgets.QLabel, "labelOffset")
        self.face_line = view.findChild(QtWidgets.QLineEdit, "lineFaceName")
        self._face_box(view)
        self.body_box = BodyBox(self, view, "")
        self.offset_row = OffsetRow(self, self.offset, self.offset_label, "")
        self.side2 = None
        try:
            self.side2 = Side2Fields(self, view)
        except Exception as _fw_err:
            _fw_log("pmfields.py:side2", _fw_err)
        if not self.cut:
            bossthrough.listen(self._depths_followed)
            self.destroyed.connect(lambda *a, call=self._depths_followed: bossthrough.unlisten(call))
        self.sync()
        self.end.activated.connect(self._end_picked)
        self.second.toggled.connect(self._second_toggled)
        sides.currentIndexChanged.connect(self.sync)
        mode.currentIndexChanged.connect(self.sync)
        try:
            from . import dblupto           # double-click a face = Up To Surface on that face (SOLIDWORKS)
            dblupto.arm(self)
        except Exception as _fw_err:
            _fw_log("pmfields.py:dblupto", _fw_err)

    def items(self):
        if self.cut:
            wanted = CUT_ITEMS
        elif self.first:
            from . import weldnext
            wanted = FIRST_ITEMS if self.cut or not weldnext.before(self.obj) else \
                ["Blind", "Up To Next"] + FIRST_ITEMS[1:]       # a structural member can be next
        else:
            wanted = BOSS_ITEMS
        have = [native_name(self.mode, i) for i in range(self.mode.count())]
        return [item for item in wanted if FREECAD_MODE[item] in have]

    def both_ways(self):
        """Whether the page stands on a Through All - Both that is stored as two directions."""
        if not self.cut:
            return self.sides.currentIndex() == TWO and native_name(self.mode) == "Blind" and bossthrough.both(self.obj)
        return (self.both and self.sides.currentIndex() == TWO and native_name(self.mode) == "Through All"
                and self.mode2 is not None and _alive(self.mode2) and native_name(self.mode2) == "Through All")

    def _depth_box(self, n):
        box = self.mode.window().findChild(QtWidgets.QAbstractSpinBox, "lengthEdit2" if n == 2 else "lengthEdit")
        return box if box is not None and _alive(box) else None

    def _depths_followed(self, obj):
        """A boss that goes Through All got other depths: FreeCAD's hidden boxes show them, for OK writes what they hold."""
        if not _alive(self.mode) or obj != self.obj:
            return
        view = self.mode.window()
        for name, prop, on in (("lengthEdit", "Length", bossthrough.has(obj, 1)), ("lengthEdit2", "Length2", bossthrough.has(obj, 2)),
                               ("taperEdit2", "TaperAngle2", bossthrough.both(obj))):
            box = view.findChild(QtWidgets.QAbstractSpinBox, name) if on else None
            if box is not None and _alive(box):
                was = box.blockSignals(True)
                try:
                    box.setProperty("rawValue", float(getattr(obj, prop)))
                finally:
                    box.blockSignals(was)

    def set_boss_through(self, n, on, two=False):
        """Direction n of a boss goes Through All (two: both do), or ends in another way again: one rebuild for all of it."""
        if two or n == 2:
            from . import weldnext
            weldnext.drop(self.obj, 2)
        update = self.mode.window().findChild(QtWidgets.QCheckBox, "checkBoxUpdateView")
        held = update is not None and update.isChecked()
        if held:
            update.setChecked(False)
        try:
            obj = self.obj
            if on:
                for k in (1, 2) if two else (n,):
                    box = self._depth_box(k)
                    if box is not None and not bossthrough.has(obj, k):
                        self.depths_were[k] = box.property("rawValue")
                if two or self.sides.currentIndex() == SYMMETRIC:
                    self.sides.setCurrentIndex(TWO if two else ONE)
                mode = self.mode2 if n == 2 else self.mode
                for combo in (self.mode, self.mode2) if two else (mode,):
                    combo.setCurrentIndex(max(native_index(combo, "Blind"), 0))
                if two:
                    bossthrough.mark(obj, "both")
                else:
                    if bossthrough.ways(obj) == "both":
                        bossthrough.mark(obj, "")
                    bossthrough.set_way(obj, n, True)
                bossthrough.follow(obj)
                self._depths_followed(obj)
            else:
                shared = bossthrough.ways(obj) == "both"
                gone = [k for k in ((1, 2) if shared else (n,)) if bossthrough.has(obj, k)]
                if shared:
                    bossthrough.mark(obj, "")
                    self.sides.setCurrentIndex(ONE)
                    taper = self.mode.window().findChild(QtWidgets.QAbstractSpinBox, "taperEdit2")
                    if taper is not None and _alive(taper):
                        taper.setProperty("rawValue", 0.0)
                else:
                    bossthrough.set_way(obj, n, False)
                for k in gone:
                    box = self._depth_box(k)
                    if box is not None and k in self.depths_were:
                        box.setProperty("rawValue", self.depths_were[k])     # the depth of before, as SOLIDWORKS offers it
        finally:
            if held and _alive(update):
                update.setChecked(True)

    def _set_both(self, on):
        """Through All - Both as two directions, or one direction again, with one rebuild for all of it."""
        update = self.mode.window().findChild(QtWidgets.QCheckBox, "checkBoxUpdateView")
        held = update is not None and update.isChecked()
        if held:
            update.setChecked(False)        # FreeCAD waits with the rebuild
        try:
            if on:
                if not self.both:
                    self.mode2_was = max(self.mode2.currentIndex(), 0)
                self.both = True
                throughboth.mark(self.obj, True)
                self._set_mode("Through All")
                self.mode2.setCurrentIndex(native_index(self.mode2, "Through All"))
                self.sides.setCurrentIndex(TWO)
            else:
                self.both = False
                throughboth.mark(self.obj, False)
                self.sides.setCurrentIndex(ONE)
                self.mode2.setCurrentIndex(self.mode2_was)
        finally:
            if held and _alive(update):
                update.setChecked(True)

    def current(self):
        text = native_name(self.mode)
        if self.both_ways():
            return "Through All - Both"
        symmetric = self.sides.currentIndex() == SYMMETRIC
        if symmetric and text == "Blind":
            return MID_PLANE
        if text == "Blind" and bossthrough.has(self.obj, 1):
            return "Through All"
        if text == "Blind" and self.choice in (None, "Up To Next") and is_up_to_next(self.obj):
            return "Up To Next"
        if symmetric and text == "Through All":
            return "Through All - Both"
        if text == "Up To Surface":
            if self.choice in (None, "Up To Next") and is_up_to_next(self.obj):
                return "Up To Next"
            if self.choice == "Up To Vertex" or (self.obj is not None and _vertex_plane(self.obj) is not None):
                return "Up To Vertex"
            if self.choice == "Offset From Surface" or (self.obj is not None and abs(float(getattr(self.obj, "Offset", 0))) > 1e-9):
                return "Offset From Surface"
            return "Up To Surface"
        return text

    def sync(self, *args):
        if not (_alive(self.mode) and _alive(self.end)):
            return
        items = self.items()
        current = self.current()
        self.end.blockSignals(True)
        if [self.end.itemText(i) for i in range(self.end.count())] != items:
            self.end.clear()
            self.end.addItems(items)
        if current in items:
            self.end.setCurrentIndex(items.index(current))
        self.end.blockSignals(False)
        symmetric = self.sides.currentIndex() == SYMMETRIC or self.both_ways()
        self.second.blockSignals(True)
        self.second.setChecked(self.sides.currentIndex() == TWO and not symmetric)
        self.second.setEnabled(True)
        self.second.setVisible(not symmetric)   # Mid Plane, Through All - Both: no Direction 2 (SolidWorks; not a grey box)
        self.second.blockSignals(False)
        view = self.mode.window()
        for name in ("line1", "line2"):         # FreeCAD's rules beside its own titles of the two directions
            line = view.findChild(QtWidgets.QFrame, name)
            if line is not None and _alive(line):
                line.hide()
        from . import pmlayout
        fold = self.second.property(pmlayout.CHEVRON)
        if isinstance(fold, QtWidgets.QWidget) and _alive(fold):
            fold.setVisible(not symmetric)      # the arrow of the Direction 2 title goes with it
            pmlayout.set_chevron(fold, self.second.isChecked())
        show_offset = current == "Offset From Surface"
        row = getattr(self, "offset_row", None)
        if row is not None and row.holder is not None:
            row.sync(show_offset)                   # SolidWorks shows Offset Distance for that one only (EX6-V2)
        else:
            for widget in (self.offset, self.offset_label):
                if widget is not None and _alive(widget):
                    widget.setVisible(show_offset)
        if native_name(self.mode) == "Blind" and self.sides.currentIndex() != SYMMETRIC:
            view = self.mode.window()
            for kind, name in ((QtWidgets.QAbstractSpinBox, "lengthEdit"), (QtWidgets.QLabel, "labelLength")):
                widget = view.findChild(kind, name)
                if widget is not None and _alive(widget):
                    widget.setVisible(current not in ("Up To Next", "Through All", "Through All - Both"))     # no depth
        self._sync_face_box(current)
        body_box = getattr(self, "body_box", None)
        if body_box is not None:
            body_box.sync(current == "Up To Body")
        side2 = getattr(self, "side2", None)
        if side2 is not None:
            side2.sync()

    def _set_mode(self, text):
        index = native_index(self.mode, text)
        if index >= 0 and index != self.mode.currentIndex():
            self.mode.setCurrentIndex(index)

    def _end_picked(self, index):
        item = self.end.itemText(index)
        self.choice = item
        if self.obj is not None and item != "Up To Next" and is_up_to_next(self.obj):
            mark_up_to_next(self.obj, False)
        symmetric = item in (MID_PLANE, "Through All - Both")
        both = (item == "Through All - Both" and self.obj is not None and self.mode2 is not None and _alive(self.mode2)
                and native_index(self.mode2, "Through All") >= 0 and throughboth.can_be(self.obj, self.was_symmetric))
        if self.both and not both:
            self._set_both(False)
        boss = item in ("Through All", "Through All - Both") and not self.cut and self.mode2 is not None \
            and _alive(self.mode2) and bossthrough.can_be(self.obj, 1, item != "Through All")
        if not self.cut and (bossthrough.has(self.obj, 1) or bossthrough.both(self.obj)) \
                and (not boss or bossthrough.both(self.obj) != (item != "Through All")):
            self.set_boss_through(1, False)
        if boss:
            self.set_boss_through(1, True, item != "Through All")
        elif both:
            self._set_both(True)
        elif symmetric:
            self._set_mode(FREECAD_MODE[item])
            self.sides.setCurrentIndex(SYMMETRIC)
        else:
            if self.sides.currentIndex() == SYMMETRIC:
                self.sides.setCurrentIndex(TWO if self.second.isChecked() else ONE)
            self._set_mode(FREECAD_MODE[item])
        if item != "Offset From Surface" and self.offset is not None and _alive(self.offset):
            try:                        # Up To Vertex and Up To Body take FreeCAD's offset too, and show no field for it
                self.offset.setProperty("rawValue", 0.0)
            except Exception as _fw_err:
                _fw_log("pmfields.py:639", _fw_err)
        if item == "Up To Next":
            QtCore.QTimer.singleShot(300, self._check_next)
        if item == "Up To Body" and getattr(self, "body_box", None) is not None:
            QtCore.QTimer.singleShot(0, self.body_box.arm_if_empty)
        if item == "Up To Vertex":
            self._watch_vertex()
        else:
            self._stop_watching()
            if self.obj is not None and self.vertex_plane is not None:
                ref = getattr(self.obj, "UpToFace", None)
                if ref and ref[0] is self.vertex_plane:
                    self.obj.UpToFace = None
                QtCore.QTimer.singleShot(0, lambda: self._drop_plane())
        if item in ("Up To Surface", "Offset From Surface") and not (self.obj is not None and getattr(self.obj, "UpToFace", None)):
            self._claim()
        elif item not in PICKING:
            _hand_on(self)
        self.sync()

    def _claim(self):
        """This box takes the next pick (SolidWorks: one box is active at a time)."""
        _rest(self)
        self.face_hold = False
        self.face_active = True

    def _check_next(self):
        """FreeCAD's "To first" found nothing (a ring over a hole): Up To Next as the depth that ends
        at the next face, set through the PM's own fields so OK keeps it."""
        try:
            obj = self.obj
            if obj is None or not _alive(self.mode) or native_name(self.mode) != "Up To Next":
                return
            from . import weldnext
            member = weldnext.find(obj)
            if not member and ("Invalid" not in obj.State or "No faces found" not in obj.getStatusString()):
                return
            depth = max(member["at"]) if member else next_depth(obj)
            if depth is None:
                return
            if member:
                weldnext.give(obj, member)
            mark_up_to_next(obj, True)
            self.choice = "Up To Next"
            self._set_mode("Blind")
            length = self.mode.window().findChild(QtWidgets.QAbstractSpinBox, "lengthEdit")
            if length is not None and _alive(length):
                if isinstance(length, QtWidgets.QDoubleSpinBox):
                    length.setValue(depth)
                else:
                    length.setProperty("rawValue", depth)
            else:
                obj.Length = depth
            obj.Document.recompute()
            self.sync()
        except Exception as error:
            try:
                import FreeCAD as App
                App.Console.PrintWarning("FreeCAD: Up To Next: %s\n" % error)
            except Exception as _fw_err:
                _fw_log("pmfields.py:683", _fw_err)

    def _drop_plane(self):
        plane, self.vertex_plane = self.vertex_plane, None
        if self.obj is not None and self.current() != "Up To Vertex":
            _drop_vertex_plane(self.obj, plane)
            try:
                self.obj.Document.recompute()
            except Exception as _fw_err:
                _fw_log("pmfields.py:692", _fw_err)
        else:
            self.vertex_plane = plane

    # Up To Vertex: the next vertex picked makes a hidden plane through it, parallel to the
    # sketch, and the extrude goes up to that plane (it follows the vertex when the part changes)
    def _watch_vertex(self):
        _rest(self)
        self.face_hold = False
        if self.watching:
            return
        try:
            import FreeCADGui as Gui
            Gui.Selection.addObserver(self)
            self.watching = True
        except Exception as _fw_err:
            _fw_log("pmfields.py:706", _fw_err)
        if self.face_line is not None and _alive(self.face_line):
            self.face_line.setPlaceholderText("Pick a vertex")
        # FreeCAD's "Select Face" pick puts up a gate that lets only faces through: take it down
        # (after FreeCAD has put it up). A Python gate is no use: FreeCAD 1.1 calls it without
        # the GIL during preselection and crashes.
        from . import safe_later as _sl; _sl.later(300, self._vertex_gate, self, "end")

    def _vertex_gate(self):
        if not self.watching or not _alive(self.end):
            return
        button = self.end.window().findChild(QtWidgets.QToolButton, "buttonFace")
        if button is not None and button.isCheckable() and button.isChecked():
            button.click()           # FreeCAD leaves its face pick and drops its gate
        try:
            import FreeCADGui as Gui
            Gui.Selection.removeSelectionGate()
        except Exception as _fw_err:
            _fw_log("pmfields.py:724", _fw_err)

    def _stop_watching(self):
        if self.watching:
            try:
                import FreeCADGui as Gui
                Gui.Selection.removeSelectionGate()
            except Exception as _fw_err:
                _fw_log("pmfields.py:732", _fw_err)
            try:
                import FreeCADGui as Gui
                Gui.Selection.removeObserver(self)
            except Exception as _fw_err:
                _fw_log("pmfields.py:737", _fw_err)
            self.watching = False

    def addSelection(self, doc, name, sub, point):
        element = sub.split(".")[-1]
        if not _alive(self.end):
            self._stop_watching()
            return
        # a vertex, or an edge (SolidWorks takes its end nearest the click: ChatGPT EX6-R2)
        if not element.startswith(("Vertex", "Edge")):
            return
        QtCore.QTimer.singleShot(0, lambda: self.watching and _page_up(self) and self._vertex_picked(doc, name, sub, point))

    def _vertex_picked(self, doc_name, name, sub, click=None):
        import FreeCAD as App
        import FreeCADGui as Gui
        obj = self.obj
        if obj is None or self.current() != "Up To Vertex":
            return
        doc = obj.Document
        holder = doc.getObject(name)
        for part in sub.split(".")[:-1]:
            found = doc.getObject(part)
            if found is not None:
                holder = found
        element = sub.split(".")[-1]
        try:
            shape = holder.Shape.getElement(element)
            if shape.ShapeType == "Edge":
                ends = [v.Point for v in shape.Vertexes]
                if not ends:
                    return
                near = App.Vector(*click) if click is not None else ends[0]
                point = min(ends, key=lambda p: p.distanceToPoint(near))
            else:
                point = shape.Point
        except Exception:
            return
        source = holder
        body = obj.getParentGeoFeatureGroup()
        if holder == obj or holder.TypeId == "PartDesign::Body" or (body is not None and holder in body.Group and
                                                                   body.Group.index(holder) >= body.Group.index(obj)):
            source = obj.BaseFeature
        if source is None:
            return
        match = [i for i, v in enumerate(source.Shape.Vertexes) if v.Point.distanceToPoint(point) < 1e-6]
        if not match:
            return
        sketch = obj.Profile[0] if isinstance(obj.Profile, (list, tuple)) else obj.Profile
        rotation = sketch.getGlobalPlacement().Rotation if sketch is not None else App.Rotation()
        pick = otherbody.here(obj, source, "Vertex%d" % (match[0] + 1))
        if pick[0] is None:
            return
        plane = _vertex_plane(obj) or _own_plane(self)
        if plane is None:
            plane = doc.addObject("PartDesign::Plane", VERTEX_PLANE)
            body.insertObject(plane, obj, False)
            plane.Label = "Up To Vertex plane"
        plane.MapMode = "Translate"
        plane.AttachmentSupport = [pick]
        plane.AttachmentOffset = App.Placement(App.Vector(0, 0, 0), rotation)
        plane.recompute()
        try:
            plane.ViewObject.Visibility = False
        except Exception as _fw_err:
            _fw_log("pmfields.py:799", _fw_err)
        obj.UpToFace = (plane, [""])
        self.vertex_plane = plane
        if self.face_line is not None and _alive(self.face_line):
            self.face_line.setText(plane.Label)
            self.face_line.setProperty("FeatureName", plane.Name)
            self.face_line.setProperty("FaceName", "")
        Gui.Selection.clearSelection()
        doc.recompute()
        self._stop_watching()
        _next_box(self)
        self.sync()

    def _second_toggled(self, on):
        self.sides.setCurrentIndex(TWO if on else ONE)
        self.sync()

    # SolidWorks' Face/Plane (or Vertex) selection box for Up To Surface, Offset From Surface and
    # Up To Vertex, in place of FreeCAD's face name line and its Select Face button
    FACE_ITEMS = ("Up To Surface", "Offset From Surface", "Up To Vertex")

    def _face_box(self, view):
        self.face_box = None
        self.face_active = False
        line = self.face_line
        if line is None or not _alive(line):
            return
        holder = line.parentWidget()
        box = QtWidgets.QListWidget(holder)
        box.setObjectName("SWStyle_UpToFaceBox")
        box.setFixedHeight(26)
        box.setToolTip("Face/Plane: click the face or plane the extrude goes up to")
        _into_direction(view, "", line, box)
        self.face_box = box
        for w in (line, view.findChild(QtWidgets.QToolButton, "buttonFace"), view.findChild(QtWidgets.QPushButton, "buttonFace"),
                  view.findChild(QtWidgets.QLabel, "labelFace")):
            if w is not None and _alive(w):
                w.hide()
                w.setMaximumHeight(0)
        try:
            from . import pmboxes
            pmboxes.bind(box, lambda row: self._clear_face(), self._clear_face)
        except Exception as _fw_err:
            _fw_log("pmfields.py:860", _fw_err)
        box.viewport().installEventFilter(self)
        try:
            import FreeCADGui as Gui
            Gui.Selection.addObserver(self._FacePicks(self))
        except Exception as _fw_err:
            _fw_log("pmfields.py:866", _fw_err)

    class _FacePicks:
        def __init__(self, owner):
            self.owner = owner

        def addSelection(self, doc, name, sub, point):
            owner = self.owner
            if owner.face_box is None or not _alive(owner.face_box):
                try:
                    import FreeCADGui as Gui
                    Gui.Selection.removeObserver(self)
                except Exception as _fw_err:
                    _fw_log("pmfields.py:879", _fw_err)
                return
            if owner.face_active and owner.current() in ("Up To Surface", "Offset From Surface"):
                QtCore.QTimer.singleShot(0, lambda: owner.face_active and _page_up(owner) and owner._face_picked(doc, name, sub))

    def eventFilter(self, watched, event):
        try:
            if self.face_box is not None and _alive(self.face_box) and watched is self.face_box.viewport() and \
                    event.type() == QtCore.QEvent.MouseButtonPress:
                if self.current() == "Up To Vertex":
                    self._watch_vertex()
                else:
                    self._claim()
                self.sync()
        except RuntimeError as _fw_err:
            _fw_log("pmfields.py:891", _fw_err)
        return False

    def _face_picked(self, doc_name, name, sub):
        import FreeCADGui as Gui
        obj = self.obj
        if obj is None:
            return
        doc = obj.Document
        holder = doc.getObject(name)
        for part in sub.split(".")[:-1]:
            found = doc.getObject(part)
            if found is not None:
                holder = found
        element = sub.split(".")[-1]
        if holder is None or holder is obj:
            return
        plane = holder.TypeId in ("PartDesign::Plane", "App::Plane") or holder.isDerivedFrom("App::Plane")
        if not plane and not element.startswith("Face"):
            return
        body = obj.getParentGeoFeatureGroup()
        if holder.TypeId == "PartDesign::Body" or (body is not None and holder in body.Group and holder.isDerivedFrom("PartDesign::Feature")
                                                   and body.Group.index(holder) >= body.Group.index(obj)):
            holder = obj.BaseFeature or holder
        name = holder.Label + ("" if plane else ":" + element)
        holder, element = otherbody.here(obj, holder, "" if plane else element)
        if holder is None:
            Gui.Selection.clearSelection()
            return
        obj.UpToFace = (holder, [element])
        if self.face_line is not None and _alive(self.face_line):
            from . import pmboxes
            self.face_line.setText(pmboxes.sw_name(name))      # pick-450: SolidWorks' Face<1>
            self.face_line.setProperty("FeatureName", holder.Name)
            self.face_line.setProperty("FaceName", element)
        otherbody.tidy(obj)
        self.face_active = False
        Gui.Selection.clearSelection()
        doc.recompute()
        _next_box(self)
        self.sync()

    def _clear_face(self):
        if self.obj is None:
            return
        self.obj.UpToFace = None
        if self.face_line is not None and _alive(self.face_line):
            self.face_line.setText("")
            self.face_line.setProperty("FeatureName", "")
            self.face_line.setProperty("FaceName", "")
        if self.current() == "Up To Vertex":
            self._watch_vertex()
        else:
            self._claim()
        self.sync()

    def _sync_face_box(self, current):
        box = self.face_box
        if box is None or not _alive(box):
            return
        view = box.window()
        for w in (self.face_line, view.findChild(QtWidgets.QToolButton, "buttonFace"),
                  view.findChild(QtWidgets.QPushButton, "buttonFace"), view.findChild(QtWidgets.QLabel, "labelFace")):
            if w is not None and _alive(w) and not w.isHidden():
                w.hide()            # FreeCAD shows them again on every end condition change
        shown = current in self.FACE_ITEMS
        box.setVisible(shown)
        if not shown:
            self.face_active = False
            return
        text = _ref_text(getattr(self.obj, "UpToFace", None) if self.obj is not None else None)
        if [box.item(i).text() for i in range(box.count())] != ([text] if text else []):
            box.clear()
            if text:
                box.addItem(text)
        if current == "Up To Vertex":
            box.setToolTip("Vertex: click the vertex the extrude goes up to")
            active = self.watching
        else:
            box.setToolTip("Face/Plane: click the face or plane the extrude goes up to")
            if not text and not getattr(self, "face_hold", False):
                self.face_active = True          # an empty required box takes the next pick
            active = self.face_active
        try:
            from . import pmboxes
            pmboxes.mark(box, active, need=not text)
        except Exception as _fw_err:
            _fw_log("pmfields.py:971", _fw_err)


def _insert_before(anchor, new):
    """Puts new in anchor's place in its parent's layout (a grid cell, or the slot before it)."""
    holder = anchor.parentWidget()
    lay = holder.layout() if holder is not None else None
    if lay is None:
        return False
    where = _holder(lay, anchor)
    if isinstance(where, QtWidgets.QBoxLayout):
        where.insertWidget(where.indexOf(anchor), new)
        return True
    if isinstance(where, QtWidgets.QGridLayout):
        r, _c, _rs, _cs = where.getItemPosition(where.indexOf(anchor))
        where.addWidget(new, r, 0, 1, max(where.columnCount(), 1))
        return True
    lay.addWidget(new)
    return True


def _into_direction(view, suffix, anchor, new):
    """Puts what an end condition asks for (its face, vertex or body, then the offset) in the depth's row, which
    those end conditions do not show: under the direction box and above Merge result and Draft, as in SOLIDWORKS.
    In anchor's place when the panel has no such row."""
    length = view.findChild(QtWidgets.QAbstractSpinBox, "lengthEdit" + suffix)
    panel = length.parentWidget() if length is not None else None
    grid = _holder(panel.layout(), length) if panel is not None else None
    if not isinstance(grid, QtWidgets.QGridLayout):
        return _insert_before(anchor, new)
    name = "SWStyle_EndRows" + suffix
    rows = panel.findChild(QtWidgets.QVBoxLayout, name)
    if rows is None:
        rows = QtWidgets.QVBoxLayout()
        rows.setObjectName(name)
        rows.setSpacing(max(grid.verticalSpacing(), 0))
        grid.addLayout(rows, _grid_cell(grid, length)[0], 0, 1, max(grid.columnCount(), 1))
    new.setParent(panel)
    rows.addWidget(new)
    return True


def _page_up(fields):
    """The page of these fields is still open. A pick waits for a running rebuild to end, and OK or Cancel can come
    first: it must not change the feature behind a closed page."""
    one = getattr(fields, "owner", None) or fields
    return _alive(one.end) and _edited() is one.obj


PICKING = ("Up To Surface", "Offset From Surface", "Up To Vertex", "Up To Body")      # end conditions with a box


def _hand_on(fields):
    """This direction's end condition has no box any more: it stops waiting for a pick, and the other direction's box
    takes the next one when it is still empty."""
    _rest(fields)
    _next_box(fields)


def _rest(fields):
    """No end condition box of either direction waits for a pick any more. The one that takes the next pick is set
    right after this: SolidWorks has one active box at a time."""
    one = getattr(fields, "owner", None) or fields
    two = getattr(one, "side2", None)
    one.face_active = False
    one.face_hold = True
    try:
        one._stop_watching()
    except Exception as _fw_err:
        _fw_log("pmfields.py:rest", _fw_err)
    if two is not None:
        two.face_active = two.watching = False
    for me in (one, two):
        if getattr(me, "body_box", None) is not None:
            me.body_box.armed = False
    try:        # FreeCAD's own Select Face of the other direction would take the click too
        button = one.end.window().findChild(QtWidgets.QAbstractButton, "buttonFace2" if fields is one else "buttonFace")
        if button is not None and button.isCheckable() and button.isChecked():
            button.click()
    except RuntimeError as _fw_err:
        _fw_log("pmfields.py:rest button", _fw_err)


def _next_box(fields):
    """A pick was taken: an end condition box that is still empty takes the next one."""
    one = getattr(fields, "owner", None) or fields
    two = getattr(one, "side2", None)
    one.face_hold = False
    for me, prop in ((one, "UpToFace"), (two, "UpToFace2")):
        if me is None or not _alive(me.end) or (me is two and not two._on()):
            continue
        current = me.current()
        if current == "Up To Body":
            if me.body_box is not None and me.body_box.target() is None:
                me.body_box.arm()
                return
        elif current in me.FACE_ITEMS and not getattr(me.obj, prop, None):
            if current != "Up To Vertex":
                me._claim()
            elif me is one:
                me._watch_vertex()
            else:
                me._watch()
            return


def _face_ref(obj, name, sub):
    """(feature, element, is_plane) a face or plane click stands for, as Up To Surface takes it."""
    doc = obj.Document
    holder = doc.getObject(name)
    for part in sub.split(".")[:-1]:
        found = doc.getObject(part)
        if found is not None:
            holder = found
    element = sub.split(".")[-1]
    if holder is None or holder is obj:
        return None
    plane = holder.TypeId in ("PartDesign::Plane", "App::Plane") or holder.isDerivedFrom("App::Plane")
    if not plane and not element.startswith("Face"):
        return None
    body = obj.getParentGeoFeatureGroup()
    if holder.TypeId == "PartDesign::Body" or (body is not None and holder in body.Group and holder.isDerivedFrom("PartDesign::Feature")
                                               and body.Group.index(holder) >= body.Group.index(obj)):
        holder = obj.BaseFeature or holder
    return holder, ("" if plane else element), plane


def _ref_text(ref):
    """The Face/Plane (Vertex) box's entry as SolidWorks shows it: a picked face as "Face<1>" and an
    Up To Vertex pick as "Vertex<1>" (pmboxes draws the number), not "Boss-Extrude3:Face16" or the name
    of the hidden plane through the vertex; a plane by its name."""
    if ref and ref[0] is not None:
        subs = ref[1] if isinstance(ref[1], (list, tuple)) else [ref[1]]
        sub = subs[0] if subs and subs[0] else ""
        if not sub and str(getattr(ref[0], "Name", "")).startswith(VERTEX_PLANE):
            support = getattr(ref[0], "AttachmentSupport", None) or []
            names = [n for _o, ns in support for n in (ns if isinstance(ns, (list, tuple)) else [ns]) if n]
            if names and names[0].startswith("Vertex"):
                return names[0]
        picked = otherbody.source(ref[0])
        return sub.split(".")[-1] if sub and not otherbody.is_plane(picked) else picked.Label
    return ""


def first_face(obj, target, side2=False):
    """The face of target that the extrude meets first (SolidWorks' Up To Body ends at the body;
    FreeCAD's Up to shape wants faces it reaches, and fails on the whole shape or on faces the
    extrude passes by)."""
    import FreeCAD as App
    import Part
    sketch = obj.Profile[0] if isinstance(obj.Profile, (list, tuple)) else obj.Profile
    wires = sketch.Shape.Wires
    face = Part.makeFace(wires, "Part::FaceMakerBullseye") if wires else None
    if face is None or face.isNull():
        return None
    from . import upbody
    d = upbody.own_direction(obj, side2)        # a cut goes the other way than a boss
    if d is None:
        return None
    body = obj.getParentGeoFeatureGroup()
    shape = target.Shape
    try:
        if body is not None and target.getParentGeoFeatureGroup() is not body:
            shape = target.getPropertyByName("Shape").copy()
            shape.Placement = target.getGlobalPlacement()
            inv = body.getGlobalPlacement().inverse()
            shape.transformShape(inv.toMatrix(), True)
    except Exception as _fw_err:
        _fw_log("pmfields.py:first_face placement", _fw_err)
    origin = face.CenterOfGravity           # a sketch with two outlines is a Compound, which has no CenterOfMass
    reach = shape.BoundBox.DiagonalLength + face.BoundBox.DiagonalLength + abs(origin.dot(d)) + 1000.0
    # Direction 1 goes to the picked body, whichever side it is on, as Up To Surface and Up To Vertex do: with Reverse
    # Direction on, a body on the other side is met going the other way
    for way in ((d,) if side2 else (d, -d)):
        prism = face.extrude(way * reach)
        best = None
        for i, f in enumerate(shape.Faces, 1):
            try:
                if f.BoundBox.intersect(prism.BoundBox) is False:
                    continue
                hit = prism.common(f)
                if hit.isNull() or hit.Area < 1e-7:
                    continue
                gap = (hit.CenterOfGravity - origin).dot(way)
            except Exception:
                continue
            if gap > 1e-7 and (best is None or gap < best[0]):
                best = (gap, "Face%d" % i)
        if best:
            return best[1]
    return None


# ---- Offset From Surface: Translate surface (SW) ---------------------------------------------
# FreeCAD moves the up-to face along the extrude direction by the offset (ProfileBased::
# addOffsetToFace). SOLIDWORKS does that only with "Translate surface" on; by default the end is
# the face offset along its own normal. With Mod/FreeWorks PMTrueOffset on (default), the
# PM shows Translate surface; off, a flat face's offset d is written to FreeCAD as d / |cos|
# (cos = face normal . extrude direction), which puts the end where a true offset puts it.
TRUE_OFFSET = "PMTrueOffset"
TRANSLATE_PROP = "SWTranslateSurface"


def true_offset_on():
    try:
        import FreeCAD as App
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(TRUE_OFFSET, True)
    except Exception:
        return False


def translates(obj, suffix=""):
    """Translate surface on? A feature from before (no setting kept) went by FreeCAD's translate, and one up to a round
    face did so whatever its setting said."""
    from . import uptoends
    if getattr(obj, TRANSLATE_PROP + suffix, True):
        return True
    return not getattr(obj, uptoends.EXACT + suffix, False) and is_round(_up_to_face(obj, suffix))


def is_round(face):
    from . import uptoends
    return face is not None and face.Surface.TypeId in uptoends.ROUND


def set_translates(obj, suffix, on):
    if obj is None:
        return
    from . import uptoends
    name = uptoends.EXACT + suffix
    if name not in obj.PropertiesList:
        obj.addProperty("App::PropertyBool", name, "Offset From Surface",
                        "Without Translate surface the end runs parallel to a round face too", 0, False, True)
    setattr(obj, name, True)
    name = TRANSLATE_PROP + suffix
    if name not in obj.PropertiesList:
        obj.addProperty("App::PropertyBool", name, "Offset From Surface",
                        "Translate surface: the end is the face moved along the extrude direction "
                        "(off: the face offset along its own normal)")
        try:
            obj.setEditorMode(name, 2)
        except Exception as _fw_err:
            _fw_log("pmfields.py:translate mode", _fw_err)
    setattr(obj, name, bool(on))


def _up_to_face(obj, suffix=""):
    ref = getattr(obj, "UpToFace" + suffix, None)
    if not ref or ref[0] is None:
        return None
    holder, subs = ref[0], ref[1] if len(ref) > 1 else []
    sub = subs[0] if subs else ""
    try:
        shape = holder.Shape.getElement(sub) if sub else holder.Shape
    except Exception:
        return None
    faces = getattr(shape, "Faces", None) or []
    return faces[0] if faces else None


def flat_normal(face):
    """The normal of a flat face (None for a curved one)."""
    try:
        if face is None or "Plane" not in face.Surface.TypeId:
            return None
        u, v = face.Surface.parameter(face.CenterOfMass)
        return face.normalAt(u, v)
    except Exception:
        return None


def extrude_direction(obj):
    """The direction FreeCAD extrudes along (kept in Direction), else the sketch normal."""
    try:
        d = getattr(obj, "Direction", None)
        if d is not None and d.Length > 1e-9:
            return d
    except Exception as _fw_err:
        _fw_log("pmfields.py:extrude direction", _fw_err)
    try:
        import FreeCAD as App
        sketch = obj.Profile[0] if isinstance(obj.Profile, (list, tuple)) else obj.Profile
        return sketch.getGlobalPlacement().Rotation.multVec(App.Vector(0, 0, 1))
    except Exception:
        return None


def offset_factor(obj, suffix=""):
    """FreeCAD's offset per SW offset distance: 1 / |cos| for a true offset from a flat face that
    is not square to the extrude direction, else 1 (Translate surface, a curved face, or unknown)."""
    if obj is None or translates(obj, suffix):
        return 1.0
    normal = flat_normal(_up_to_face(obj, suffix))
    direction = extrude_direction(obj)
    if normal is None or direction is None or normal.Length < 1e-12 or direction.Length < 1e-12:
        return 1.0
    c = abs(normal.dot(direction)) / (normal.Length * direction.Length)
    if c < 1e-3:
        return 1.0          # the face runs along the extrude direction: no end there to offset
    return 1.0 / c


# Persist only the conversion used for an explicitly edited planar offset.
# Unmarked distances in existing parts keep their original axial meaning.
_NORMAL_SCALE = "SWNormalOffsetScale"


def _next_direction(obj):
    """The direction the next rebuild extrudes along. Direction still holds the last one, which is old
    when the profile's plane was turned. In the body's own coordinates, like Direction and the target face."""
    try:
        axis = getattr(obj, "ReferenceAxis", None)
        sketch = obj.Profile[0]
        if not obj.UseCustomVector and sketch.TypeId == "Sketcher::SketchObject" and (
                not axis or axis[0] is None or (axis[0] == sketch and list(axis[1]) == ["N_Axis"])):
            import FreeCAD as App
            return sketch.Placement.Rotation.multVec(App.Vector(0, 0, 1))
    except Exception as err:
        _fw_log("pmfields.py:offset direction", err)
    return extrude_direction(obj)


def _planar_scale(obj, suffix):
    import math
    ref = getattr(obj, "UpToFace" + suffix, None)
    if not ref or ref[0] is None or not ref[0].isValid():
        return None
    names = ref[1]
    if len(names) > 1 or any("?" in name for name in names):
        return None
    if not names and len(ref[0].Shape.Faces) != 1:
        return None
    normal = flat_normal(_up_to_face(obj, suffix))
    direction = _next_direction(obj)
    if normal is None or direction is None or normal.Length < 1e-12 or direction.Length < 1e-12:
        return None
    c = abs(normal.dot(direction)) / (normal.Length * direction.Length)
    return 1.0 / c if math.isfinite(c) and c >= 1e-3 else None


def _remember_scale(obj, suffix, scale):
    name = _NORMAL_SCALE + suffix
    if name not in obj.PropertiesList:
        obj.addProperty("App::PropertyFloat", name, "Offset From Surface",
                        "Axial distance per unit of normal distance at the last rebuild", 1)
        obj.setEditorMode(name, 2)
    if abs(getattr(obj, name) - scale) > 1e-12:
        setattr(obj, name, scale)


def _distance_update(obj, suffix, *, apply=False):
    """Return True for a managed distance still needing a rebuild."""
    import math
    previous = getattr(obj, _NORMAL_SCALE + suffix, None)
    if previous is None or translates(obj, suffix) or getattr(obj, "Type" + suffix, "") != "UpToFace":
        return False
    if suffix and str(getattr(obj, "SideType", "")) != "Two sides":
        return False
    name = "Offset" + suffix
    current = float(getattr(obj, name))
    if abs(current) < 1e-12:
        return False
    scale = _planar_scale(obj, suffix)
    if scale is None or not math.isfinite(previous) or previous < 1.0 - 1e-10:
        return True
    if abs(scale - previous) <= 1e-11 * scale:
        return False
    if apply and not any(k == name for k, _ in obj.ExpressionEngine):
        setattr(obj, name, (current / previous) * scale)
        _remember_scale(obj, suffix, scale)
    return True


def _follow_distance(obj):
    if obj.TypeId not in ("PartDesign::Pad", "PartDesign::Pocket"):
        return
    if not hasattr(obj, _NORMAL_SCALE) and not hasattr(obj, _NORMAL_SCALE + "2"):
        return
    if _edited() == obj:
        return
    for suffix in ("", "2"):
        _distance_update(obj, suffix, apply=True)


def check_distance(obj):
    for suffix in ("", "2"):
        if not hasattr(obj, _NORMAL_SCALE + suffix) or translates(obj, suffix):
            continue
        if getattr(obj, "Type" + suffix, "") != "UpToFace":
            continue
        if suffix and str(getattr(obj, "SideType", "")) != "Two sides":
            continue
        ref = getattr(obj, "UpToFace" + suffix, None)
        if ("Touched" in obj.State or not obj.isValid() or not ref or ref[0] is None
                or "Touched" in ref[0].State or _distance_update(obj, suffix)):
            raise RuntimeError("Cannot export %s. Check the offset face and rebuild." % obj.Label)

class OffsetRow(QtCore.QObject):
    """SolidWorks' Offset Distance with Reverse offset under the face box (Offset From Surface),
    driving FreeCAD's offset field (hidden). Both sides move past the target for a positive
    FreeCAD offset. A positive distance without Reverse must stop short on either side."""

    def __init__(self, owner, native, label, suffix):
        super().__init__(owner)
        self.native, self.label = native, label
        self.holder = None
        if native is None:
            return
        holder = QtWidgets.QWidget(native.parentWidget())
        holder.setObjectName("SWStyle_OffsetRow" + suffix)
        lay = QtWidgets.QVBoxLayout(holder)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        # A unit prefix such as the first m of mm is not a preview.
        # Keep the original precision when re-editing a previous feature.
        from .filletpm import _spin
        self.spin = _spin(holder, "SWStyle_OffsetDistance" + suffix, "mm", 0.0, 1e5)
        self.spin.setDecimals(12)
        self.spin.setToolTip("Offset Distance from the face or plane")
        self.reverse = QtWidgets.QCheckBox("Reverse offset", holder)
        self.reverse.setObjectName("SWStyle_ReverseOffset" + suffix)
        self.reverse.setToolTip("Offset past the face instead of short of it")
        self.suffix = suffix
        self.owner = owner
        self.translate = QtWidgets.QCheckBox("Translate surface", holder)
        self.translate.setObjectName("SWStyle_TranslateSurface" + suffix)
        self.translate.setToolTip("The end is the face moved along the extrude direction "
                                  "(off: the face offset along its own normal)")
        lay.addWidget(self.spin)
        lay.addWidget(self.reverse)
        lay.addWidget(self.translate)
        self.translate.setVisible(False)
        if not _into_direction(native.window(), suffix, native, holder):
            holder.deleteLater()
            return
        self.holder = holder
        self.read()
        self.spin.valueChanged.connect(lambda *a: self.write())
        self.reverse.toggled.connect(lambda *a: self.write())
        self.translate.toggled.connect(self._translate_toggled)
        holder.hide()

    def _obj(self):
        return getattr(self.owner, "obj", None)

    def _factor(self):
        try:
            return offset_factor(self._obj(), self.suffix)
        except Exception as _fw_err:
            _fw_log("pmfields.py:offset factor", _fw_err)
            return 1.0

    def _way(self):
        """-1.0 for a feature from an older file whose positive offset stops short of its face."""
        try:
            from . import uptoends
            return uptoends.offset_way(self._obj(), 2 if self.suffix else 1)
        except Exception as _fw_err:
            _fw_log("pmfields.py:offset way", _fw_err)
            return 1.0

    def _translate_toggled(self, on):
        try:
            set_translates(self._obj(), self.suffix, on)
            if is_round(_up_to_face(self._obj(), self.suffix)):
                self._obj().recompute()         # the distance is the same number, so FreeCAD's field does not do it
        except Exception as _fw_err:
            _fw_log("pmfields.py:translate", _fw_err)
        self.write()

    def _sync_translate(self, shown):
        """Translate surface: shown with PMTrueOffset on, for a flat or round face (or none picked yet).
        A new Offset From Surface (no offset yet) starts with it off, as in SOLIDWORKS."""
        obj = self._obj()
        # A saved mode travels with the part, independent of the opening profile.
        on = bool(shown) and obj is not None and (
            true_offset_on() or TRANSLATE_PROP + self.suffix in obj.PropertiesList)
        if on:
            face = _up_to_face(obj, self.suffix)
            on = face is None or flat_normal(face) is not None or is_round(face)
        if on and TRANSLATE_PROP + self.suffix not in obj.PropertiesList and abs(self._value()) < 1e-12:
            try:
                set_translates(obj, self.suffix, False)
            except Exception as _fw_err:
                _fw_log("pmfields.py:translate new", _fw_err)
        if on:
            self.translate.blockSignals(True)
            self.translate.setChecked(translates(obj, self.suffix))
            self.translate.blockSignals(False)
        set_shown(self.translate, on)

    def _value(self):
        try:
            v = self.native.property("rawValue")
            if v is None:
                v = self.native.value()
            return float(v)
        except Exception:
            return 0.0

    def read(self):
        v = -self._value() * self._way() / self._factor()
        for w, val in ((self.spin, abs(v)), (self.reverse, v < -1e-12)):
            w.blockSignals(True)
            if w is self.spin:
                w.setValue(val)
            else:
                w.setChecked(val)
            w.blockSignals(False)

    def write(self):
        want = self.spin.value() * (1.0 if self.reverse.isChecked() else -1.0) * self._way() * self._factor()
        obj = self._obj()
        if obj is not None and abs(want) > 1e-12 and not translates(obj, self.suffix):
            scale = _planar_scale(obj, self.suffix)
            if scale is not None and not any(k == "Offset" + self.suffix for k, _ in obj.ExpressionEngine):
                _remember_scale(obj, self.suffix, scale)
        if abs(self._value() - want) > 1e-9:
            if isinstance(self.native, QtWidgets.QDoubleSpinBox):
                self.native.setValue(want)
            else:
                self.native.setProperty("rawValue", want)

    def sync(self, shown):
        if self.holder is None or not _alive(self.holder):
            return
        for w in (self.native, self.label):
            if w is not None and _alive(w) and not w.isHidden():
                w.hide()
        if shown and not (self.spin.hasFocus() or self.holder.isVisible()):
            self.read()
        elif shown and (true_offset_on() or not translates(self._obj(), self.suffix)):
            self.write()        # the face or the direction changed: keep the offset distance
        try:
            self._sync_translate(shown)
        except Exception as _fw_err:
            _fw_log("pmfields.py:translate sync", _fw_err)
        set_shown(self.holder, shown)       # also before the PM is first shown (look audit Z1)


class BodyBox(QtCore.QObject):
    """SolidWorks' Solid/Surface Body box for Up To Body, over FreeCAD's Up to shape controls: a
    click on a body puts it in the box, and FreeCAD is given the face of it the extrude meets."""
    NATIVE = ("upToShapeList", "upToShapeFaces", "buttonShape", "buttonShapeFace", "checkBoxAllFaces",
              "lineShapeName", "listWidgetReferences")

    def __init__(self, owner, view, suffix):
        super().__init__(owner)
        self.owner, self.view, self.suffix = owner, view, suffix
        self.prop = "UpToShape" + suffix
        self.box = None
        self.armed = False
        self.line = view.findChild(QtWidgets.QLineEdit, "lineShapeName" + suffix)
        self.list = view.findChild(QtWidgets.QListWidget, "listWidgetReferences" + suffix)
        self.button = view.findChild(QtWidgets.QAbstractButton, "buttonShape" + suffix)
        anchor = view.findChild(QtWidgets.QWidget, "upToShapeList" + suffix) or self.line
        if anchor is None or self.line is None:
            return
        box = QtWidgets.QListWidget(anchor.parentWidget())
        box.setObjectName("SWStyle_UpToBodyBox" + suffix)
        box.setFixedHeight(26)
        box.setToolTip("Solid/Surface Body: click the body the extrude goes up to")
        if not _into_direction(view, suffix, anchor, box):
            box.deleteLater()
            return
        self.box = box
        try:
            from . import pmboxes
            pmboxes.bind(box, lambda row: self.clear(), self.clear)
        except Exception as _fw_err:
            _fw_log("pmfields.py:bodybox bind", _fw_err)
        box.viewport().installEventFilter(self)
        try:
            import FreeCADGui as Gui
            self.picks = self._Picks(self)
            Gui.Selection.addObserver(self.picks)
        except Exception as _fw_err:
            _fw_log("pmfields.py:bodybox observer", _fw_err)
        self._hide_natives()
        box.hide()

    def _alive(self):
        return self.box is not None and _alive(self.box)

    def _hide_natives(self):
        for n in self.NATIVE:
            w = self.view.findChild(QtWidgets.QWidget, n + self.suffix)
            if w is not None and _alive(w) and not w.isHidden():
                w.hide()          # FreeCAD shows them again on every end condition change
        try:
            if self.button is not None and _alive(self.button) and self.button.isCheckable() and self.button.isChecked():
                self.button.click()     # FreeCAD's own shape pick would take the click too
        except RuntimeError as _fw_err:
            _fw_log("pmfields.py:bodybox native pick", _fw_err)

    def target(self):
        obj = getattr(self.owner, "obj", None)
        refs = getattr(obj, self.prop, None) if obj is not None else None
        for ref in refs or []:
            if ref and ref[0] is not None:
                return ref[0]
        return None

    def text(self):
        t = otherbody.source(self.target())
        return (getattr(t, "Tip", None) or t).Label if t is not None else ""

    def arm(self):
        _rest(self.owner)
        self.armed = True
        try:        # FreeCAD goes on taking faces for the other direction until another pick of its own begins
            if self.button is not None and _alive(self.button) and self.button.isCheckable() and not self.button.isChecked():
                self.button.click()
                self.button.click()
        except RuntimeError as _fw_err:
            _fw_log("pmfields.py:bodybox end face pick", _fw_err)
        try:
            import FreeCADGui as Gui
            Gui.Selection.clearSelection()
        except Exception as _fw_err:
            _fw_log("pmfields.py:bodybox clear sel", _fw_err)

    def arm_if_empty(self):
        if self._alive() and self.box.isVisible() and self.target() is None:
            self.arm()
        self._resync()

    def put(self, target):
        """target in the box: FreeCAD's line and face list hold it as its Up to shape pick does."""
        obj = self.owner.obj
        face = first_face(obj, target, side2=bool(self.suffix))
        if face is None:
            import FreeCAD as App
            App.Console.PrintWarning("FreeCAD: Up To Body: the extrude does not reach %s\n" % target.Label)
            try:
                import FreeCADGui as Gui
                Gui.getMainWindow().statusBar().showMessage("The extrude does not reach %s. Select another body." % target.Label, 8000)
            except Exception as _fw_err:
                _fw_log("pmfields.py:bodybox message", _fw_err)
            return False
        setattr(obj, self.prop, [(target, [face])])
        if self.line is not None and _alive(self.line):
            self.line.setText("%s#%s" % (target.Document.Name, target.Name))
        if self.list is not None and _alive(self.list):
            self.list.clear()
            self.list.addItem(face)
        self.armed = False
        obj.Document.recompute()
        _next_box(self.owner)
        return True

    def clear(self):
        obj = getattr(self.owner, "obj", None)
        try:
            if obj is not None:
                setattr(obj, self.prop, [])
            if self.line is not None and _alive(self.line):
                self.line.setText("")
            if self.list is not None and _alive(self.list):
                self.list.clear()
        except Exception as _fw_err:
            _fw_log("pmfields.py:bodybox clear", _fw_err)
        self.arm()
        self._resync()

    class _Picks:
        def __init__(self, owner):
            self.owner = owner

        def addSelection(self, doc, name, sub, point):
            me = self.owner
            if not me._alive():
                try:
                    import FreeCADGui as Gui
                    Gui.Selection.removeObserver(self)
                except Exception as _fw_err:
                    _fw_log("pmfields.py:bodybox unobserve", _fw_err)
                return
            if me.armed and me.box.isVisible():
                QtCore.QTimer.singleShot(0, lambda: me.armed and _page_up(me.owner) and me._picked(name, sub))

    def _picked(self, name, sub):
        import FreeCADGui as Gui
        obj = self.owner.obj
        doc = obj.Document
        holder = doc.getObject(name)
        for part in sub.split(".")[:-1]:
            found = doc.getObject(part)
            if found is not None:
                holder = found
        if holder is None or holder is obj or not hasattr(holder, "Shape") or holder.Shape.isNull() or not holder.Shape.Faces:
            return
        body = obj.getParentGeoFeatureGroup()
        if holder.TypeId == "PartDesign::Body":
            holder = holder.Tip or holder
        elif body is not None and holder in body.Group and body.Group.index(holder) >= body.Group.index(obj):
            holder = obj.BaseFeature or holder
        try:
            # another body is picked as it is now, and named so in the box
            holder = otherbody.whole(obj, holder)
            if holder is not None:
                self.put(holder)
                otherbody.tidy(obj)
        except Exception as error:
            import FreeCAD as App
            App.Console.PrintWarning("FreeCAD: Up To Body: %s\n" % error)
        Gui.Selection.clearSelection()
        self._resync()

    def eventFilter(self, watched, event):
        try:
            if self._alive() and watched is self.box.viewport() and event.type() == QtCore.QEvent.MouseButtonPress:
                self.arm()
                self._resync()
        except RuntimeError as _fw_err:
            _fw_log("pmfields.py:bodybox press", _fw_err)
        return False

    def _resync(self):
        if self._alive():
            self.sync(self.box.isVisible())

    def sync(self, shown):
        if not self._alive():
            return
        self._hide_natives()
        set_shown(self.box, shown)
        if not shown:
            self.armed = False
            return
        text = self.text()
        if [self.box.item(i).text() for i in range(self.box.count())] != ([text] if text else []):
            self.box.clear()
            if text:
                self.box.addItem(text)
        try:
            from . import pmboxes
            pmboxes.mark(self.box, self.armed, need=not text)
        except Exception as _fw_err:
            _fw_log("pmfields.py:bodybox mark", _fw_err)


# SolidWorks' Direction 2 End Condition list (Extrude and Cut-Extrude); a first feature has nothing
# to go through or up to next
ITEMS2 = ["Blind", "Through All", "Up To Next", "Up To Vertex", "Up To Surface", "Offset From Surface", "Up To Body"]
FIRST_ITEMS2 = ["Blind", "Up To Vertex", "Up To Surface", "Offset From Surface", "Up To Body"]
VERTEX_PLANE2 = VERTEX_PLANE + "2"


def set_shown(w, on):
    """Show or hide w for good: also a widget the page has not shown yet (isVisible() is False for every
    row until the page is on screen, and a row never hidden by hand is shown with its parent)."""
    if w is None or not _alive(w):
        return
    if w.isHidden() == on or not w.testAttribute(QtCore.Qt.WA_WState_ExplicitShowHide):
        w.setVisible(on)


class Side2Fields(QtCore.QObject):
    """Direction 2 as SolidWorks has it: its own End Condition list with the Face/Plane, Vertex and
    Solid/Surface Body boxes and Offset Distance, over FreeCAD 1.1's second-side mode (Type2,
    UpToFace2, Offset2, UpToShape2)."""
    FACE_ITEMS = ("Up To Surface", "Offset From Surface", "Up To Vertex")

    def __init__(self, owner, view):
        super().__init__(owner.end)
        self.owner = owner
        self.obj = owner.obj
        self.view = view
        self.mode = view.findChild(QtWidgets.QComboBox, "changeMode2")
        if self.mode is None or self.obj is None or not hasattr(self.obj, "Type2"):
            raise RuntimeError("no second side here")
        panel = self.mode.parentWidget()
        grid = _holder(panel.layout(), self.mode)
        self.end = QtWidgets.QComboBox(panel)
        self.end.setObjectName("SWStyle_EndCondition2")
        self.end.setSizePolicy(self.mode.sizePolicy())
        if isinstance(grid, QtWidgets.QGridLayout):
            r, c, _rs, _cs = _grid_cell(grid, self.mode)
            grid.addWidget(self.end, r, c)
        elif isinstance(grid, QtWidgets.QBoxLayout):
            grid.insertWidget(grid.indexOf(self.mode), self.end)
        else:
            panel.layout().addWidget(self.end)
        self.mode.hide()
        self.offset = view.findChild(QtWidgets.QAbstractSpinBox, "offsetEdit2")
        self.offset_label = view.findChild(QtWidgets.QLabel, "labelOffset2")
        self.face_line = view.findChild(QtWidgets.QLineEdit, "lineFaceName2")
        self.choice = None
        self.watching = False
        self.face_active = False
        self.vertex_plane = _vertex_plane(self.obj, "UpToFace2")
        self.face_box = None
        if self.face_line is not None:
            box = QtWidgets.QListWidget(self.face_line.parentWidget())
            box.setObjectName("SWStyle_UpToFaceBox2")
            box.setFixedHeight(26)
            if _into_direction(view, "2", self.face_line, box):
                self.face_box = box
                box.hide()
                box.viewport().installEventFilter(self)
                try:
                    from . import pmboxes
                    pmboxes.bind(box, lambda row: self._clear_face(), self._clear_face)
                except Exception as _fw_err:
                    _fw_log("pmfields.py:side2 bind", _fw_err)
            else:
                box.deleteLater()
        self.body_box = BodyBox(self, view, "2")
        self.offset_row = OffsetRow(self, self.offset, self.offset_label, "2")
        try:
            from . import facehover
            facehover.faces_only(self, lambda me: me.face_active and me.face_box is not None and _alive(me.face_box)
                                 and me.face_box.isVisible() and me.current() in ("Up To Surface", "Offset From Surface"))
        except Exception as _fw_err:
            _fw_log("pmfields.py:side2 facehover", _fw_err)
        try:
            import FreeCADGui as Gui
            self.picks = self._Picks(self)
            Gui.Selection.addObserver(self.picks)
        except Exception as _fw_err:
            _fw_log("pmfields.py:side2 observer", _fw_err)
        self.end.activated.connect(self._picked)
        nextside2.listen(self._next_followed)
        self.end.destroyed.connect(lambda *a, call=self._next_followed: nextside2.unlisten(call))
        # FreeCAD shows its own fields of both directions again on this change: Direction 1 is put right with it
        self.mode.currentIndexChanged.connect(lambda *a: owner.sync() if _alive(owner) else None)

    def _on(self):
        return _alive(self.owner.sides) and self.owner.sides.currentIndex() == TWO and not self.owner.both_ways()

    def items(self):
        from . import weldnext
        wanted = ITEMS2 if self.owner.cut or not self.owner.first else FIRST_ITEMS2 if not weldnext.before(self.obj) else \
            ["Blind", "Up To Next"] + FIRST_ITEMS2[1:]          # a structural member can be next
        have = [native_name(self.mode, i) for i in range(self.mode.count())]
        return [item for item in wanted if FREECAD_MODE[item] in have]

    def current(self):
        text = native_name(self.mode)
        if text == "Blind" and bossthrough.has(self.obj, 2):
            return "Through All"
        if text in ("Blind", "Up To Surface") and self.choice in (None, "Up To Next"):
            from . import weldnext
            if nextside2.has(self.obj) or weldnext.kept(self.obj, 2):
                return "Up To Next"
        if text != "Up To Surface":
            return text
        if self.choice in self.FACE_ITEMS:
            return self.choice
        if _vertex_plane(self.obj, "UpToFace2") is not None:
            return "Up To Vertex"
        if abs(float(getattr(self.obj, "Offset2", 0))) > 1e-9:
            return "Offset From Surface"
        return "Up To Surface"

    def _set_mode(self, text):
        index = native_index(self.mode, text)
        if index >= 0 and index != self.mode.currentIndex():
            self.mode.setCurrentIndex(index)

    def _picked(self, index):
        item = self.end.itemText(index)
        self.choice = item
        if item == "Up To Next":
            QtCore.QTimer.singleShot(300, self._check_next)
        else:
            from . import weldnext
            weldnext.drop(self.obj, 2)
            nextside2.mark(self.obj, False)
        boss = item == "Through All" and not self.owner.cut and bossthrough.can_be(self.obj, 2)
        if not boss and bossthrough.has(self.obj, 2):
            self.owner.set_boss_through(2, False)
        if boss:
            self.owner.set_boss_through(2, True)
        else:
            self._set_mode(FREECAD_MODE[item])
        if item != "Offset From Surface" and self.offset is not None and _alive(self.offset):
            try:
                self.offset.setProperty("rawValue", 0.0)
            except Exception as _fw_err:
                _fw_log("pmfields.py:side2 offset", _fw_err)
        if item == "Up To Vertex":
            self._watch()
        else:
            self.watching = False
            plane = self.vertex_plane
            if plane is not None:
                ref = getattr(self.obj, "UpToFace2", None)
                if ref and ref[0] is plane:
                    self.obj.UpToFace2 = None
                    self._line("", "", "")
                QtCore.QTimer.singleShot(0, self._drop_plane)
        if item in ("Up To Surface", "Offset From Surface"):
            self._claim()
        if item == "Up To Body":
            QtCore.QTimer.singleShot(0, self.body_box.arm_if_empty)
        elif item not in PICKING:
            _hand_on(self)
        self.sync()

    def _check_next(self):
        """A structural member is next: Direction 2 as the depth that ends there, in the page's own field so that OK keeps it."""
        try:
            # (it may show a depth or a face by now, nextside2: a member can be nearer)
            if not _alive(self.mode) or self.current() != "Up To Next":
                return
            from . import weldnext
            member = weldnext.find(self.obj, 2)
            if not member:
                return
            weldnext.give(self.obj, member, 2)
            self._set_mode("Blind")
            self.owner._depth_box(2).setProperty("rawValue", max(member["at"]))
            self.obj.Document.recompute()
            self.sync()
        except Exception as error:
            import FreeCAD as App
            App.Console.PrintWarning("FreeCAD: Up To Next: %s\n" % error)

    def _next_followed(self, obj):
        """Up To Next got another depth or face: FreeCAD's hidden fields show it, for OK writes what they hold."""
        if obj != self.obj or not _alive(self.mode):
            return
        box = self.mode.window().findChild(QtWidgets.QAbstractSpinBox, "lengthEdit2")
        index = native_index(self.mode, "Blind" if obj.Type2 == "Length" else "Up To Surface")
        if index < 0 or box is None or not _alive(box):
            return
        was = self.mode.blockSignals(True), box.blockSignals(True)
        try:
            if obj.Type2 == "Length":
                box.setProperty("rawValue", float(obj.Length2))
            else:
                holder, names = obj.UpToFace2
                self._line(holder.Label + ":" + names[0], holder.Name, names[0])
            self.mode.setCurrentIndex(index)
        finally:
            self.mode.blockSignals(was[0])
            box.blockSignals(was[1])

    def _claim(self):
        """This box takes the next pick (SolidWorks: one box is active at a time)."""
        _rest(self)
        self.face_active = True

    def _drop_plane(self):
        plane, self.vertex_plane = self.vertex_plane, None
        if self.current() != "Up To Vertex":
            _drop_vertex_plane(self.obj, plane)
            try:
                self.obj.Document.recompute()
            except Exception as _fw_err:
                _fw_log("pmfields.py:side2 drop", _fw_err)
        else:
            self.vertex_plane = plane

    def _watch(self):
        self._claim()
        self.face_active = False
        self.watching = True
        button = self.view.findChild(QtWidgets.QToolButton, "buttonFace2")

        def gate():
            try:
                if button is not None and _alive(button) and button.isCheckable() and button.isChecked():
                    button.click()       # FreeCAD leaves its face pick and drops its gate
                import FreeCADGui as Gui
                Gui.Selection.removeSelectionGate()
            except Exception as _fw_err:
                _fw_log("pmfields.py:side2 gate", _fw_err)
        QtCore.QTimer.singleShot(300, gate)

    def _line(self, text, feature, face):
        if self.face_line is not None and _alive(self.face_line):
            self.face_line.setText(text)
            self.face_line.setProperty("FeatureName", feature)
            self.face_line.setProperty("FaceName", face)

    class _Picks:
        def __init__(self, owner):
            self.owner = owner

        def addSelection(self, doc, name, sub, point):
            me = self.owner
            if me.face_box is None or not _alive(me.face_box) or not _alive(me.end):
                try:
                    import FreeCADGui as Gui
                    Gui.Selection.removeObserver(self)
                except Exception as _fw_err:
                    _fw_log("pmfields.py:side2 unobserve", _fw_err)
                return
            if not me._on():
                return
            cur = me.current()
            element = sub.split(".")[-1]
            if cur == "Up To Vertex" and me.watching and element.startswith(("Vertex", "Edge")):
                QtCore.QTimer.singleShot(0, lambda: me.watching and _page_up(me) and me._vertex_picked(name, sub, point))
            elif cur in ("Up To Surface", "Offset From Surface") and me.face_active:
                QtCore.QTimer.singleShot(0, lambda: me.face_active and _page_up(me) and me._face_picked(name, sub))

    def _face_picked(self, name, sub):
        import FreeCADGui as Gui
        ref = _face_ref(self.obj, name, sub)
        if ref is None:
            return
        holder, element, plane = ref
        name = holder.Label + (":" + element if element else "")
        holder, element = otherbody.here(self.obj, holder, element)
        if holder is None:
            Gui.Selection.clearSelection()
            return
        self.obj.UpToFace2 = (holder, [element])
        self._line(name, holder.Name, element)
        otherbody.tidy(self.obj)
        self.face_active = False
        Gui.Selection.clearSelection()
        self.obj.Document.recompute()
        _next_box(self)
        self.sync()

    def _vertex_picked(self, name, sub, click=None):
        import FreeCAD as App
        import FreeCADGui as Gui
        obj = self.obj
        if self.current() != "Up To Vertex" or not self.watching:
            return
        doc = obj.Document
        holder = doc.getObject(name)
        for part in sub.split(".")[:-1]:
            found = doc.getObject(part)
            if found is not None:
                holder = found
        try:
            shape = holder.Shape.getElement(sub.split(".")[-1])
            if shape.ShapeType == "Edge":
                ends = [v.Point for v in shape.Vertexes]
                near = App.Vector(*click) if click is not None else ends[0]
                point = min(ends, key=lambda p: p.distanceToPoint(near))
            else:
                point = shape.Point
        except Exception:
            return
        body = obj.getParentGeoFeatureGroup()
        source = holder
        if holder == obj or holder.TypeId == "PartDesign::Body" or (body is not None and holder in body.Group and
                                                                   body.Group.index(holder) >= body.Group.index(obj)):
            source = obj.BaseFeature
        if source is None:
            return
        match = [i for i, v in enumerate(source.Shape.Vertexes) if v.Point.distanceToPoint(point) < 1e-6]
        if not match:
            return
        sketch = obj.Profile[0] if isinstance(obj.Profile, (list, tuple)) else obj.Profile
        rotation = sketch.getGlobalPlacement().Rotation if sketch is not None else App.Rotation()
        pick = otherbody.here(obj, source, "Vertex%d" % (match[0] + 1))
        if pick[0] is None:
            return
        plane = _vertex_plane(obj, "UpToFace2") or _own_plane(self)
        if plane is None:
            plane = doc.addObject("PartDesign::Plane", VERTEX_PLANE2)
            body.insertObject(plane, obj, False)
            plane.Label = "Up To Vertex plane"
        plane.MapMode = "Translate"
        plane.AttachmentSupport = [pick]
        plane.AttachmentOffset = App.Placement(App.Vector(0, 0, 0), rotation)
        plane.recompute()
        try:
            plane.ViewObject.Visibility = False
        except Exception as _fw_err:
            _fw_log("pmfields.py:side2 plane", _fw_err)
        obj.UpToFace2 = (plane, [""])
        self.vertex_plane = plane
        self._line(plane.Label, plane.Name, "")
        self.watching = False
        Gui.Selection.clearSelection()
        doc.recompute()
        _next_box(self)
        self.sync()

    def _clear_face(self):
        self.obj.UpToFace2 = None
        self._line("", "", "")
        if self.current() == "Up To Vertex":
            self._watch()
        else:
            self._claim()
        self.sync()

    def eventFilter(self, watched, event):
        try:
            if self.face_box is not None and _alive(self.face_box) and watched is self.face_box.viewport() and \
                    event.type() == QtCore.QEvent.MouseButtonPress:
                if self.current() == "Up To Vertex":
                    self._watch()
                else:
                    self._claim()
                self.sync()
        except RuntimeError as _fw_err:
            _fw_log("pmfields.py:side2 press", _fw_err)
        return False

    def sync(self):
        if not (_alive(self.end) and _alive(self.mode)):
            return
        on = self._on()
        items = self.items()
        cur = self.current()
        self.end.blockSignals(True)
        if [self.end.itemText(i) for i in range(self.end.count())] != items:
            self.end.clear()
            self.end.addItems(items)
        if cur in items:
            self.end.setCurrentIndex(items.index(cur))
        self.end.blockSignals(False)
        # while the PM is being built nothing is visible yet, so a Direction 2 list that should be hidden
        # was never hidden and the layout showed "Blind" under the unticked title (look audit Z1)
        set_shown(self.end, on)
        for name in ("changeMode2", "typeLabel2", "lineFaceName2", "buttonFace2"):
            w = self.view.findChild(QtWidgets.QWidget, name)
            if w is not None and _alive(w) and not w.isHidden():
                w.hide()
        if native_name(self.mode) == "Blind":
            for name in ("lengthEdit2", "labelLength2"):
                w = self.view.findChild(QtWidgets.QWidget, name)
                if w is not None and _alive(w):
                    set_shown(w, on and cur not in ("Up To Next", "Through All"))      # no depth
        if self.offset_row.holder is not None:
            self.offset_row.sync(on and cur == "Offset From Surface")
        else:
            for w in (self.offset, self.offset_label):
                if w is not None and _alive(w):
                    w.setVisible(on and cur == "Offset From Surface")
        box = self.face_box
        if box is not None and _alive(box):
            shown = on and cur in self.FACE_ITEMS
            box.setVisible(shown)
            if shown:
                text = _ref_text(getattr(self.obj, "UpToFace2", None))
                if [box.item(i).text() for i in range(box.count())] != ([text] if text else []):
                    box.clear()
                    if text:
                        box.addItem(text)
                if cur == "Up To Vertex":
                    box.setToolTip("Vertex: click the vertex Direction 2 goes up to")
                    active = self.watching
                else:
                    box.setToolTip("Face/Plane: click the face or plane Direction 2 goes up to")
                    active = self.face_active
                try:
                    from . import pmboxes
                    pmboxes.mark(box, active, need=not text)
                except Exception as _fw_err:
                    _fw_log("pmfields.py:side2 mark", _fw_err)
            else:
                self.face_active = False
                self.watching = False
        self.body_box.sync(on and cur == "Up To Body")


class ShellOutward(QtCore.QObject):
    def __init__(self, owner, inward):
        super().__init__(owner)
        self.inward = inward
        self.box = QtWidgets.QCheckBox("Shell outward", inward.parentWidget())
        self.box.setObjectName("SWStyle_ShellOutward")
        layout = _holder(inward.parentWidget().layout(), inward)
        if isinstance(layout, QtWidgets.QGridLayout):
            row, column, rows, columns = _grid_cell(layout, inward)
            layout.addWidget(self.box, row, column, rows, columns)
        else:
            layout.insertWidget(layout.indexOf(inward), self.box)
        inward.hide()
        self.box.setChecked(not inward.isChecked())
        self.box.toggled.connect(lambda on: inward.setChecked(not on))
        inward.toggled.connect(self._follow)

    def _follow(self, on):
        if _alive(self.box) and self.box.isChecked() == on:
            self.box.blockSignals(True)
            self.box.setChecked(not on)
            self.box.blockSignals(False)


class ShellFields(QtCore.QObject):
    """Thickness, then Faces to Remove, Shell outward, Show preview: SolidWorks' order."""

    DEFAULTS = (("modeComboBox", "label_2"), ("joinComboBox", "label_3"))

    def __init__(self, view, panel):
        super().__init__(panel)
        layout = panel.layout()
        value = panel.findChild(QtWidgets.QWidget, "Value")
        label = panel.findChild(QtWidgets.QLabel, "label")
        refs = panel.findChild(QtWidgets.QListWidget, "listWidgetReferences")
        self.pick = panel.findChild(QtWidgets.QToolButton, "buttonRefSel")
        if not isinstance(layout, QtWidgets.QVBoxLayout) or value is None or refs is None:
            return
        grid = _holder(layout, value)
        row = QtWidgets.QHBoxLayout()
        for widget in (label, value):
            if widget is not None:
                if grid is not None:
                    grid.removeWidget(widget)
                row.addWidget(widget, 0 if widget is label else 1)
        layout.insertLayout(0, row)
        refs.setToolTip("Faces to Remove")
        refs.setMaximumHeight(110)
        # SolidWorks' list is always picking: the toggle button goes, a click on the list re-arms it
        if self.pick is not None:
            self.pick.hide()
            refs.viewport().installEventFilter(self)
        for combo_name, label_name in self.DEFAULTS:
            combo = panel.findChild(QtWidgets.QComboBox, combo_name)
            if combo is not None and combo.currentIndex() == 0:
                combo.hide()
                text = panel.findChild(QtWidgets.QLabel, label_name)
                if text is not None:
                    text.hide()
        crossing = panel.findChild(QtWidgets.QCheckBox, "checkIntersection")
        if crossing is not None and not crossing.isChecked():
            crossing.hide()
        self._preview(view, layout)

    def _preview(self, view, layout):
        final = view.findChild(QtWidgets.QCheckBox, "showFinalCheckBox")
        if final is None:
            return
        box = final.parentWidget()
        while box is not None and "TaskPreviewParameters" not in box.metaObject().className():
            box = box.parentWidget()
        self.show = QtWidgets.QCheckBox("Show preview")
        self.show.setObjectName("SWStyle_ShowPreview")
        self.show.setChecked(final.isChecked())
        layout.addWidget(self.show)
        self.show.toggled.connect(final.setChecked)
        final.toggled.connect(lambda on: _alive(self.show) and self.show.isChecked() != on and self.show.setChecked(on))
        if box is not None:
            box.hide()

    def eventFilter(self, watched, event):
        if not isinstance(event, QtCore.QEvent):
            return False        # a stale PySide wrapper (QLayoutItem etc.) can arrive here
        if event.type() == QtCore.QEvent.MouseButtonPress and _alive(self.pick) and not self.pick.isChecked():
            self.pick.setChecked(True)
        return False


OWN = ("SWStyle_EndCondition", "SWStyle_EndCondition2", "SWStyle_Direction2", "SWStyle_UpToFaceBox",
       "SWStyle_UpToFaceBox2", "SWStyle_UpToBodyBox", "SWStyle_UpToBodyBox2", "SWStyle_OffsetRow", "SWStyle_OffsetRow2")


def _undo_partial(view, sides, mode):
    """ExtrudeFields failed part way: its widgets go, FreeCAD's come back (so nothing shows twice)."""
    try:
        purge_stale(view)
        for name in OWN:
            for w in view.findChildren(QtWidgets.QWidget, name):
                if isinstance(w, QtWidgets.QWidget):
                    w.hide()
                    w.setObjectName("")
                    w.deleteLater()
        for w in (sides, mode, view.findChild(QtWidgets.QLabel, "sidesLabel"), view.findChild(QtWidgets.QComboBox, "changeMode2"),
                  view.findChild(QtWidgets.QLabel, "side2Label")):
            if isinstance(w, QtWidgets.QWidget):
                w.setMaximumHeight(16777215)
                w.setMaximumWidth(16777215)
        for w in (mode, sides, view.findChild(QtWidgets.QLabel, "sidesLabel")):
            if isinstance(w, QtWidgets.QWidget):
                w.show()
    except Exception as _fw_err:
        _fw_log("pmfields.py:undo partial", _fw_err)


def install(view):
    """Marks FreeCAD's own widget, not the view: the Tasks view outlives each panel."""
    sides = view.findChild(QtWidgets.QComboBox, "sidesMode")
    mode = view.findChild(QtWidgets.QComboBox, "changeMode")
    if sides is not None and view.findChild(QtWidgets.QAbstractSpinBox, "revolveAngle") is not None:
        sides = None        # FreeCAD 26.3's Revolve / Groove has a Sides list too: revolvepm dresses it, not Extrude's fields
    if sides is not None and mode is not None and sides.count() == 3 and not sides.property(DONE):
        sides.setProperty(DONE, True)
        for attempt in (1, 2):
            try:
                purge_stale(view)
                ExtrudeFields(sides, sides, mode, view.findChild(QtWidgets.QLabel, "side2Label"))
                break
            except Exception as error:
                _undo_partial(view, sides, mode)        # a stale wrapper mid-way: take ours out, FreeCAD's back, try again
                if attempt == 2:
                    raise
    inward = view.findChild(QtWidgets.QCheckBox, "checkReverse")
    if inward is not None and not inward.property(DONE):
        inward.setProperty(DONE, True)
        ShellOutward(inward, inward)
        panel = inward.parentWidget()
        if panel is not None and panel.findChild(QtWidgets.QWidget, "listWidgetReferences") is not None:
            ShellFields(view, panel)
    try:
        from . import extrudepm
        purge_stale(view)
        extrudepm.install(view)
    except Exception as error:
        import FreeCAD as App
        App.Console.PrintLog("FreeCAD: extrude rows: %s\n" % error)
