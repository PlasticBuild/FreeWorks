# SPDX-License-Identifier: LGPL-2.1-or-later
"""featurecopy-050: Ctrl+drag a feature from the FeatureManager tree onto the part to copy it, as in SolidWorks.

SolidWorks: hold Ctrl and drag a feature from the FeatureManager tree onto a face of the part; a copy of the
feature is made there. It works for Boss-Extrude, Cut-Extrude, Revolve, Hole Wizard holes, Fillet and
Chamfer. The copy is not linked to the original (changing one does not change the other). Shift+drag moves
instead (not done here).

Here, on a drop in a 3D view of the same document while Ctrl is held:

- a sketch-based feature (Pad, Pocket, Revolution, Groove, Hole, any PartDesign feature with a Profile that
  is a sketch) dropped on a flat face of the same body: its sketch is copied, attached to that face
  (FlatFace) with the middle of its geometry at the drop point, and the feature is copied onto the new
  sketch. A sketch that refers to other geometry (external geometry) asks first, as SolidWorks does for
  relations it cannot keep: Delete those relations, or Cancel;
- a Fillet or Chamfer dropped on an edge (or a face: all its edges) of the body's last feature: copied
  with the same size onto that edge;
- the copy goes at the rollback point (after the body's Tip), in one undo step ("Copy Pad");
- anything else is refused with a note in the status bar.

While dragging over the part with Ctrl held, the tag at the pointer says what will happen
("Copy Pad onto Face6"), like the tree's own drag tag.

featuremove-050: Shift+drag moves the feature instead (SolidWorks: Shift+drag moves, Ctrl+drag copies):
- a sketch-based feature: its own sketch is attached to the face dropped on, with the middle of its geometry at
  the drop point. The face must be there before the feature (on the feature it is built on): the face picked on
  the part as shown is found again on that earlier feature (same plane, holds the drop point). A face made by
  the feature itself or by a later one is refused ("That face is made by Boss or a later feature");
- a Fillet or Chamfer: moved onto the edge (or face) dropped on, found again the same way on the feature it is
  built on (same length and middle);
- one undo step ("Move Boss"); later features that no longer rebuild are counted in the status bar note.
Its own switch, off by default: Mod/FreeWorks/FeatureMoveDrag (bool). Either switch arms the drop watch.

featurecopy-050 r2, copy into another part's window (our side-by-side video; SolidWorks copies a feature into
another part when both windows are shown, Window > Tile): with FeatureCopyDrag AND FeatureCopyOtherWindow on, a
Ctrl+drop on a 3D view of ANOTHER document copies the feature into that part's body the same way (sketch features
onto a flat face, Fillet/Chamfer onto an edge of its last feature). Nothing of the first part is linked from the
copy: the feature and its sketch are made new in the other document and their settings copied by value; links
to the first part are re-pointed (its sketch -> the new sketch, its origin axes and planes -> the other body's
origin) or cleared, and the status bar says what was cleared. Relations to other geometry are deleted in the copy
(asked first). The other part's window becomes the active one, as the drop is made there. Moves (Shift) stay in
one part.

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/FeatureCopyDrag (bool),
Mod/FreeWorks/FeatureCopyOtherWindow (bool, needs FeatureCopyDrag too).
Hook: fmtree.Model.mimeData calls arm() when a drag starts (nothing is installed before the first drag).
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


import FreeCAD as App

PARAM = "FeatureCopyDrag"
MOVE_PARAM = "FeatureMoveDrag"          # featuremove-050
OTHER_PARAM = "FeatureCopyOtherWindow"  # featurecopy-050 r2
MIME = "application/x-freeworks-features"      # fmtree.Model.MIME
BODY = "PartDesign::Body"
DRESSUP = ("PartDesign::Fillet", "PartDesign::Chamfer")

_state = {"filter": None, "view": None, "doc": None, "src": None, "sub": None}
LATER = object()        # a drop target in a window that is not the active one: it is made active at the drop


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


def other_enabled():
    try:
        return enabled() and App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(OTHER_PARAM, False)
    except Exception:
        return False


def move_enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(MOVE_PARAM, False)
    except Exception:
        return False


# ---------------------------------------------------------------------------- what can go where (no GUI)

def body_of(obj):
    try:
        for parent in obj.InList:
            if parent.TypeId == BODY and obj in parent.Group:
                return parent
    except Exception as _fw_err:
        _fw_log("treedrag.py:body", _fw_err)
    return None


def profile_sketch(feat):
    """The sketch a sketch-based feature is made from, or None."""
    try:
        prof = getattr(feat, "Profile", None)
        obj = prof[0] if isinstance(prof, (tuple, list)) else prof
        if obj is not None and obj.TypeId == "Sketcher::SketchObject":
            return obj
    except Exception as _fw_err:
        _fw_log("treedrag.py:profile", _fw_err)
    return None


def kind_of(feat):
    """"sketch" (copied onto a face), "dressup" (onto an edge) or None (not copied this way)."""
    if feat is None:
        return None
    if getattr(feat, "TypeId", "") in DRESSUP:
        return "dressup"
    if str(getattr(feat, "TypeId", "")).startswith("PartDesign::") and profile_sketch(feat) is not None:
        return "sketch"
    return None


def _element(obj, comp):
    try:
        return obj.Shape.getElement(comp)
    except Exception:
        return None


def _planar(face):
    try:
        return type(face.Surface).__name__ == "Plane" or face.Surface.isPlanar()
    except Exception:
        try:
            return type(face.Surface).__name__ == "Plane"
        except Exception:
            return False


def _target(body, obj):
    """The feature whose faces a drop on obj (a feature of the body, or the body itself) is on."""
    if obj is None:
        return None
    if obj.TypeId == BODY:
        return obj.Tip if obj is body else None
    return obj if body_of(obj) is body else None


def other_doc(feat, obj):
    """The drop is on another document than the feature's."""
    try:
        return obj is not None and obj.Document is not feat.Document
    except Exception:
        return False


def body_at(feat, obj):
    """The body a copy of feat dropped on obj goes into: feat's own, or (another part) obj's."""
    if not other_doc(feat, obj):
        return body_of(feat)
    if obj.TypeId == BODY:
        return obj
    return body_of(obj)


def plan(feat, obj, comp):
    """What a drop of feat on obj's comp ("Face6", "Edge3") does: (target, None) or (None, why not)."""
    kind = kind_of(feat)
    if kind is None:
        return None, "Ctrl+drag copies Extrude, Cut, Revolve, Hole, Fillet and Chamfer features"
    if body_of(feat) is None:
        return None, "%s is not in a body" % feat.Label
    if other_doc(feat, obj) and not other_enabled():
        return None, "Copying into another part is off"
    body = body_at(feat, obj)
    if body is None or getattr(body, "Tip", None) is None:
        return None, "Drop the copy on a face of a body with a feature in it"
    target = _target(body, obj)
    if target is None:
        return None, "Drop the copy on a face of %s" % body.Label
    comp = comp or ""
    if kind == "sketch":
        if not comp.startswith("Face"):
            return None, "Drop %s on a flat face" % feat.Label
        if not _planar(_element(target, comp)):
            return None, "%s is not flat" % comp
        return target, None
    if target is not body.Tip:
        return None, "Drop %s on the part as it is now (roll forward first)" % feat.Label
    if not (comp.startswith("Edge") or comp.startswith("Face")):
        return None, "Drop %s on an edge" % feat.Label
    return target, None


def tag(feat, obj, comp):
    """The text at the pointer while dragging: what a drop here does."""
    target, why = plan(feat, obj, comp)
    if target is None:
        return why
    return "Copy %s onto %s" % (feat.Label, comp)


# ---------------------------------------------------------------------------- the copy (no GUI)

def _geometry_middle(sketch):
    """The middle of the sketch's own geometry, in the sketch's coordinates."""
    box = None
    try:
        for i, geo in enumerate(sketch.Geometry):
            try:
                if sketch.getConstruction(i):
                    continue
            except Exception:
                pass
            b = geo.toShape().BoundBox
            if box is None:
                box = b
            else:
                box.add(b)
    except Exception as _fw_err:
        _fw_log("treedrag.py:middle", _fw_err)
    if box is None:
        return App.Vector(0, 0, 0)
    return App.Vector(box.Center.x, box.Center.y, 0)


def _place(sketch, target, comp, point):
    sketch.AttachmentSupport = [(target, comp)]
    sketch.MapMode = "FlatFace"
    sketch.AttachmentOffset = App.Placement()
    sketch.recompute()
    if point is None:
        return
    try:
        here = sketch.Placement.inverse().multVec(App.Vector(*point))
        mid = _geometry_middle(sketch)
        sketch.AttachmentOffset = App.Placement(App.Vector(here.x - mid.x, here.y - mid.y, 0), App.Rotation())
        sketch.recompute()
    except Exception as _fw_err:
        _fw_log("treedrag.py:offset", _fw_err)


def outside_refs(sketch):
    """How many pieces of other geometry the sketch refers to (its external geometry)."""
    try:
        return len(sketch.ExternalGeo) - 2      # the two axes come first
    except Exception:
        return 0


def _drop_outside(sketch):
    try:
        count = outside_refs(sketch)
        while count:
            sketch.delExternal(count - 1)       # all edges of a face go with one of them
            count, before = outside_refs(sketch), count
            if count >= before:
                break
    except Exception as _fw_err:
        _fw_log("treedrag.py:external", _fw_err)


def _show_only(new, old_tip, sketch=None):
    try:
        import FreeCADGui as Gui
        if sketch is not None and sketch.ViewObject is not None:
            sketch.ViewObject.Visibility = False
        if new.ViewObject is not None:
            new.ViewObject.Visibility = True
        if old_tip is not None and old_tip is not new and old_tip.ViewObject is not None:
            old_tip.ViewObject.Visibility = False
        del Gui
    except Exception as _fw_err:
        _fw_log("treedrag.py:show", _fw_err)


def copy(feat, obj, comp, point=None, ask=None):
    """Copy feat onto obj's comp (as a drop there). point: the 3D point dropped on (sketch features).
    ask(text) -> True to go on when the sketch refers to other geometry (deleted in the copy).
    Returns (new feature, None) or (None, why not)."""
    target, why = plan(feat, obj, comp)
    if target is None:
        return None, why
    kind = kind_of(feat)
    sketch = profile_sketch(feat) if kind == "sketch" else None
    if sketch is not None and outside_refs(sketch):
        text = ("The sketch of %s refers to other geometry of the part. The copy cannot keep those "
                "relations. Delete them in the copy?" % feat.Label)
        if ask is not None and not ask(text):
            return None, "Copy cancelled"
    cross = other_doc(feat, obj)
    body = body_at(feat, obj)
    doc = body.Document
    old_tip = body.Tip
    cleared = []
    doc.openTransaction("Copy %s" % feat.Label)
    try:
        new_sketch = None
        if kind == "sketch":
            new_sketch = clone_sketch(sketch, doc) if cross else doc.copyObject(sketch, False)
            _drop_outside(new_sketch)
            body.addObject(new_sketch)
            _place(new_sketch, target, comp, point)
        new = clone(feat, doc) if cross else doc.copyObject(feat, False)
        if kind == "sketch":
            subs = feat.Profile[1] if isinstance(feat.Profile, (tuple, list)) else []
            new.Profile = (new_sketch, list(subs) if subs else [""])
        else:
            new.Base = (target, [comp])
        body.addObject(new)
        cleared = repoint(feat, new, sketch, new_sketch, body)
        doc.recompute()
        _show_only(new, old_tip, new_sketch)
        doc.commitTransaction()
    except Exception as err:
        doc.abortTransaction()
        _fw_log("treedrag.py:copy", err)
        return None, "Could not copy %s: %s" % (feat.Label, err)
    if cleared:
        return new, "Copied %s as %s into %s; cleared: %s" % (feat.Label, new.Label, doc.Label, ", ".join(cleared))
    return new, None


# ---------------------------------------------------------------------------- copy into another document

SKIP = ("Label", "Label2", "Shape", "BaseFeature", "Profile", "Base", "AddSubShape", "_Body", "ExpressionEngine",
        "Visibility", "Placement", "SuppressedShape", "Suppressed")


def _is_link(obj, name):
    try:
        return "Link" in obj.getTypeIdOfProperty(name)
    except Exception:
        return False


def clone(feat, doc):
    """A new object of feat's type in doc, with feat's settings (not its links) copied by value."""
    new = doc.addObject(feat.TypeId, feat.Name)
    try:
        new.Label = feat.Label
    except Exception as _fw_err:
        _fw_log("treedrag.py:label", _fw_err)
    for name in feat.PropertiesList:
        if name in SKIP or _is_link(feat, name):
            continue
        try:
            setattr(new, name, getattr(feat, name))
        except Exception:
            pass                        # read-only or output properties
    return new


def clone_sketch(sketch, doc):
    """A new sketch in doc with sketch's geometry and the relations among its own geometry and the axes."""
    new = doc.addObject("Sketcher::SketchObject", sketch.Name)
    try:
        new.Label = sketch.Label
    except Exception as _fw_err:
        _fw_log("treedrag.py:sk-label", _fw_err)
    new.Geometry = list(sketch.Geometry)
    keep = []
    for c in sketch.Constraints:
        ids = [getattr(c, k, -2000) for k in ("First", "Second", "Third")]
        if all(i >= -2 or i == -2000 for i in ids):         # -1/-2 = the sketch's own H/V axes, <= -3 outside
            keep.append(c)
    new.Constraints = keep
    return new


def _map(value, old_sketch, new_sketch, body, cleared, name):
    """A link value of the copy, re-pointed: the first sketch -> the new one, an origin axis or plane of the first
    body -> the same one of body; anything else of another document or the first part -> None."""
    def one(o):
        if o is None:
            return o
        if old_sketch is not None and o is old_sketch:
            return new_sketch
        if o.Document is body.Document and (body_of(o) is body or o is body or _origin_of(o) is body):
            return o
        role = getattr(o, "Role", None)
        if role:
            try:
                for f in body.Origin.OriginFeatures:
                    if getattr(f, "Role", None) == role:
                        return f
            except Exception as _fw_err:
                _fw_log("treedrag.py:origin", _fw_err)
        if o.Document is not body.Document or o.TypeId != BODY:
            cleared.append(name)
            return None
        return o
    if isinstance(value, tuple) and value and hasattr(value[0], "TypeId"):
        o = one(value[0])
        return None if o is None else (o,) + tuple(value[1:])
    if isinstance(value, list):
        out = [_map(v, old_sketch, new_sketch, body, cleared, name) for v in value]
        return [v for v in out if v is not None]
    if hasattr(value, "TypeId"):
        return one(value)
    return value


def _origin_of(o):
    try:
        for parent in o.InList:
            if parent.TypeId == "App::Origin":
                for b in parent.InList:
                    if b.TypeId == BODY:
                        return b
    except Exception:
        return None
    return None


def repoint(feat, new, old_sketch, new_sketch, body):
    """Links of the copy that still point at the first feature's sketch or at another part are re-pointed or
    cleared (a Revolution's axis on its sketch, an Up To Face...). Returns the names of cleared settings."""
    cleared = []
    for name in getattr(new, "PropertiesList", []):
        if name in ("Profile", "Base", "BaseFeature", "_Body") or not _is_link(new, name):
            continue
        try:
            value = getattr(new, name)
            src = getattr(feat, name, value)
            if value is None and src is not None and new.Document is not feat.Document:
                value = src                     # clone() left links out: map the first feature's
            if value is None or value == [] or value == ():
                continue
            mapped = _map(value, old_sketch, new_sketch, body, cleared, name)
            if mapped is not value:
                setattr(new, name, mapped)
        except Exception as _fw_err:
            _fw_log("treedrag.py:repoint", _fw_err)
    return sorted(set(cleared))


# ---------------------------------------------------------------------------- Shift+drag: move (no GUI)

def built_on(feat):
    """The feature feat is built on (its BaseFeature, a dress-up's Base), or None (the body's first)."""
    try:
        base = getattr(feat, "BaseFeature", None)
        if base is None and getattr(feat, "TypeId", "") in DRESSUP and feat.Base:
            base = feat.Base[0]
        return base
    except Exception as _fw_err:
        _fw_log("treedrag.py:built-on", _fw_err)
        return None


def _vertex(point):
    import Part
    return Part.Vertex(App.Vector(*point))


def same_face(base, shown, comp, point=None):
    """The name on base of the flat face comp of shown (the part as it is shown), or None."""
    if base is shown:
        return comp
    face = _element(shown, comp)
    if face is None:
        return None
    try:
        normal = face.normalAt(0, 0)
        probe = _vertex(point) if point is not None else _vertex((face.CenterOfMass.x, face.CenterOfMass.y,
                                                                    face.CenterOfMass.z))
        for i, f in enumerate(base.Shape.Faces):
            if not _planar(f):
                continue
            if f.normalAt(0, 0).dot(normal) < 0.9999:
                continue
            if f.distToShape(probe)[0] < 1e-6:
                return "Face%d" % (i + 1)
    except Exception as _fw_err:
        _fw_log("treedrag.py:same-face", _fw_err)
    return None


def same_edge(base, shown, comp):
    """The name on base of the edge comp of shown, or None."""
    if base is shown:
        return comp
    edge = _element(shown, comp)
    if edge is None:
        return None
    try:
        mid = edge.CenterOfMass
        for i, e in enumerate(base.Shape.Edges):
            if abs(e.Length - edge.Length) < 1e-6 and (e.CenterOfMass - mid).Length < 1e-6:
                return "Edge%d" % (i + 1)
    except Exception as _fw_err:
        _fw_log("treedrag.py:same-edge", _fw_err)
    return None


def plan_move(feat, obj, comp, point=None):
    """Where a Shift+drop of feat on obj's comp puts it: ((feature, element), None) or (None, why not)."""
    kind = kind_of(feat)
    if kind is None:
        return None, "Shift+drag moves Extrude, Cut, Revolve, Hole, Fillet and Chamfer features"
    body = body_of(feat)
    if body is None:
        return None, "%s is not in a body" % feat.Label
    if other_doc(feat, obj):
        return None, "Shift+drag moves a feature within its own part; Ctrl+drag copies it into another"
    shown = _target(body, obj)
    if shown is None:
        return None, "Drop %s on a face of %s" % (feat.Label, body.Label)
    base = built_on(feat)
    if base is None:
        return None, "%s is the first feature of %s and cannot move onto it" % (feat.Label, body.Label)
    comp = comp or ""
    if kind == "sketch":
        if not comp.startswith("Face"):
            return None, "Drop %s on a flat face" % feat.Label
        if not _planar(_element(shown, comp)):
            return None, "%s is not flat" % comp
        name = same_face(base, shown, comp, point)
    elif comp.startswith("Edge"):
        name = same_edge(base, shown, comp)
    elif comp.startswith("Face"):
        name = same_face(base, shown, comp, point) if _planar(_element(shown, comp)) else None
    else:
        return None, "Drop %s on an edge" % feat.Label
    if name is None:
        return None, "That face or edge is made by %s or a later feature" % feat.Label
    return (base, name), None


def move(feat, obj, comp, point=None):
    """Move feat onto obj's comp (a Shift+drop there). Returns (feat, note) or (None, why not)."""
    where, why = plan_move(feat, obj, comp, point)
    if where is None:
        return None, why
    base, name = where
    doc = feat.Document
    body = body_of(feat)
    doc.openTransaction("Move %s" % feat.Label)
    try:
        if kind_of(feat) == "sketch":
            _place(profile_sketch(feat), base, name, point)
        else:
            feat.Base = (base, [name])
        doc.recompute()
        doc.commitTransaction()
    except Exception as err:
        doc.abortTransaction()
        _fw_log("treedrag.py:move", err)
        return None, "Could not move %s: %s" % (feat.Label, err)
    broken = 0
    try:
        broken = sum(1 for o in body.Group if "Invalid" in o.State or "Error" in o.State)
    except Exception as _fw_err:
        _fw_log("treedrag.py:broken", _fw_err)
    note = "Moved %s" % feat.Label
    if broken:
        note += "; %d feature%s no longer rebuild%s" % (broken, "s" if broken > 1 else "", "" if broken > 1 else "s")
    return feat, note


def move_tag(feat, obj, comp, point=None):
    where, why = plan_move(feat, obj, comp, point)
    return why if where is None else "Move %s onto %s" % (feat.Label, comp)


# ---------------------------------------------------------------------------- the drop on a 3D view (GUI)

def _gui():
    import FreeCADGui as Gui
    from PySide import QtCore, QtGui, QtWidgets
    return Gui, QtCore, QtGui, QtWidgets


def _dragged(mime):
    """The one feature dragged from the tree, or None."""
    try:
        if not mime.hasFormat(MIME):
            return None
        doc = App.getDocument(_state["src"]) if _state["src"] else App.ActiveDocument
        names = [n for n in bytes(mime.data(MIME)).decode().split("\n") if n]
        if doc is None or len(names) != 1:
            return None
        return doc.getObject(names[0])
    except Exception as _fw_err:
        _fw_log("treedrag.py:dragged", _fw_err)
        return None


def _graphics(widget):
    """The 3D viewer (QGraphicsView) a widget is in, or None."""
    _G, _C, _QG, QtWidgets = _gui()
    w = widget
    while w is not None:
        try:
            if w.metaObject().className() == "Gui::View3DInventorViewer":
                return w
        except Exception:
            return None
        w = w.parentWidget()
    return None


def _view_for(widget, doc):
    """FreeCAD's Python view showing widget, when it shows doc (or another part, with that switch on); else None.
    A window that is not the active one is NOT activated while the drag goes on (the manager pane would move to it
    mid-drag with PerWindowManagerPane): LATER is returned and the window is made active at the drop."""
    Gui, _C, _QG, QtWidgets = _gui()
    try:
        from . import splitports
        if splitports.is_split():
            view = splitports._view_of(widget)
            if view is not None:
                mw = Gui.getMainWindow()
                if hasattr(mw, "getActiveWindow") and mw.getActiveWindow() != view:
                    mw.setActiveWindow(view)
                return view if _shows(view, doc) or other_enabled() else None
    except Exception as _fw_err:
        _fw_log("treedrag.py:split", _fw_err)
    sub = widget
    while sub is not None and not isinstance(sub, QtWidgets.QMdiSubWindow):
        sub = sub.parentWidget()
    if sub is None:
        return None
    shown = _doc_of_sub(sub)
    if shown is not None and shown is not doc and not other_enabled():
        return None                     # another part's window: left alone unless copying there is on
    area = sub.mdiArea()
    if area is not None and area.activeSubWindow() is not sub:
        _state["sub"] = sub
        return LATER
    gdoc = Gui.ActiveDocument
    if gdoc is None or (gdoc.Document is not doc and not other_enabled()):
        return None
    return gdoc.ActiveView


def _activate_later():
    """At the drop: the window dropped on becomes the active one; its view, or None."""
    Gui, _C, _QG, _W = _gui()
    sub, _state["sub"] = _state["sub"], None
    try:
        area = sub.mdiArea() if sub is not None else None
        if area is None:
            return None
        if area.activeSubWindow() is not sub:
            area.setActiveSubWindow(sub)
        gdoc = Gui.ActiveDocument
        return gdoc.ActiveView if gdoc is not None else None
    except Exception as _fw_err:
        _fw_log("treedrag.py:activate", _fw_err)
        return None


def _later_tag(feat, mode):
    """The tag over a window that is not the active one (no pick until the drop)."""
    shown = _doc_of_sub(_state["sub"])
    other = shown is not None and shown is not feat.Document
    if mode == "move":
        return (False, "Shift+drag moves a feature within its own part") if other else \
            (True, "Move %s here" % feat.Label)
    return True, ("Copy %s into %s" % (feat.Label, shown.Label)) if other else ("Copy %s here" % feat.Label)


def _doc_of_sub(sub):
    try:
        from . import windowmenu
        return windowmenu.document_of(sub)
    except Exception:
        return None


def _shows(view, doc):
    """After a viewport was made the active view: it is a view of doc."""
    try:
        gdoc = _gui()[0].ActiveDocument
        return view is not None and gdoc is not None and gdoc.Document is doc
    except Exception:
        return False


def coin_point(viewer, widget, pos):
    """A drag position on widget as the viewer's pixel (Coin: device pixels, y up), as View3DInventorViewer
    .fromQPoint does for View.getCursorPos()."""
    vp = viewer.viewport() if hasattr(viewer, "viewport") else viewer
    p = vp.mapFromGlobal(widget.mapToGlobal(pos))
    dpr = vp.devicePixelRatioF() if hasattr(vp, "devicePixelRatioF") else 1.0
    height = int(round(vp.height() * dpr))
    return int(round(p.x() * dpr)), height - int(round(p.y() * dpr)) - 1


def _pick(view, xy):
    try:
        info = view.getObjectInfo(xy)
    except Exception as _fw_err:
        _fw_log("treedrag.py:pick", _fw_err)
        return None, None, None
    if not info:
        return None, None, None
    doc = App.getDocument(info.get("Document")) if info.get("Document") else None
    obj = doc.getObject(info.get("Object")) if doc is not None and info.get("Object") else None
    point = (info.get("x"), info.get("y"), info.get("z")) if info.get("x") is not None else None
    return obj, info.get("Component") or "", point


def _pos(event):
    try:
        return event.position().toPoint()
    except Exception:
        return event.pos()


def _ctrl(event):
    _G, QtCore, _QG, _W = _gui()
    try:
        return bool(event.modifiers() & QtCore.Qt.ControlModifier)
    except Exception:
        return False


def _mode(event):
    """"copy" (Ctrl, copy switch on), "move" (Shift, move switch on) or None."""
    _G, QtCore, _QG, _W = _gui()
    try:
        mods = event.modifiers()
    except Exception:
        return None
    ctrl = bool(mods & QtCore.Qt.ControlModifier)
    shift = bool(mods & QtCore.Qt.ShiftModifier)
    if ctrl and not shift and enabled():
        return "copy"
    if shift and not ctrl and move_enabled():
        return "move"
    return None


def _hold_text(feat):
    ways = []
    if enabled():
        ways.append("Ctrl to copy")
    if move_enabled():
        ways.append("Shift to move")
    return "Hold %s %s here" % (" or ".join(ways), feat.Label)


def _says(text):
    try:
        _gui()[0].getMainWindow().statusBar().showMessage(text, 4000)
    except Exception as _fw_err:
        _fw_log("treedrag.py:says", _fw_err)


def _tag(text):
    _G, _C, QtGui, QtWidgets = _gui()
    try:
        if text:
            QtWidgets.QToolTip.showText(QtGui.QCursor.pos() + _C.QPoint(16, 8), text)
        else:
            QtWidgets.QToolTip.hideText()
    except Exception as _fw_err:
        _fw_log("treedrag.py:tag", _fw_err)


def _ask(text):
    _G, _C, _QG, QtWidgets = _gui()
    box = QtWidgets.QMessageBox(QtWidgets.QMessageBox.Warning, "Copy Confirmation", text,
                                QtWidgets.QMessageBox.NoButton, _G.getMainWindow())
    delete = box.addButton("Delete", QtWidgets.QMessageBox.AcceptRole)
    box.addButton("Cancel", QtWidgets.QMessageBox.RejectRole)
    box.exec()
    return box.clickedButton() is delete


def _make_filter():
    _G, QtCore, _QG, _W = _gui()
    E = QtCore.QEvent

    class _DropFilter(QtCore.QObject):
        """Drags from the tree over a 3D view: Ctrl held = copy the feature where it is dropped, Shift = move it."""

        def eventFilter(self, obj, event):
            t = event.type()
            if t not in (E.DragEnter, E.DragMove, E.Drop, E.DragLeave):
                return False
            try:
                if t == E.DragLeave:
                    if _state["view"] is not None:
                        _tag("")
                    _state["view"] = None
                    _state["sub"] = None
                    return False
                if not (enabled() or move_enabled()):
                    return False
                feat = _dragged(event.mimeData())
                viewer = _graphics(obj) if feat is not None else None
                if viewer is None:
                    return False
                if t == E.DragEnter:
                    _state["view"] = _view_for(obj, feat.Document)
                    if _state["view"] is None:
                        return False
                    event.setDropAction(QtCore.Qt.MoveAction)
                    event.accept()
                    return True
                view = _state["view"]
                if view is None:
                    return False
                mode = _mode(event)
                if mode is None:
                    _tag(_hold_text(feat))
                    event.ignore()
                    return True
                if view is LATER:
                    if t == E.DragMove:
                        good, text = _later_tag(feat, mode)
                        _tag(text)
                        if good:
                            event.setDropAction(QtCore.Qt.MoveAction)
                            event.accept()
                        else:
                            event.ignore()
                        return True
                    view = _activate_later()
                    if view is None:
                        _tag("")
                        _state["view"] = None
                        event.ignore()
                        return True
                hit, comp, point = _pick(view, coin_point(viewer, obj, _pos(event)))
                if t == E.DragMove:
                    if mode == "move":
                        target, _why = plan_move(feat, hit, comp, point)
                        _tag(move_tag(feat, hit, comp, point) if hit is not None else "")
                    else:
                        target, _why = plan(feat, hit, comp)
                        _tag(tag(feat, hit, comp) if hit is not None else "")
                    if target is None:
                        event.ignore()
                    else:
                        event.setDropAction(QtCore.Qt.MoveAction)   # the tree offers Move only; nothing is
                        event.accept()                              # removed from it (no removeRows)
                    return True
                _tag("")
                _state["view"] = None
                event.setDropAction(QtCore.Qt.MoveAction)
                event.accept()
                if mode == "move":
                    _done, note = move(feat, hit, comp, point)
                    _says(note)
                    return True
                new, why = copy(feat, hit, comp, point, ask=_ask)
                _says(why if why else "Copied %s as %s" % (feat.Label, new.Label))
                return True
            except Exception as _fw_err:
                _fw_log("treedrag.py:filter", _fw_err)
                return False

    return _DropFilter


def arm():
    """fmtree: a drag is starting. With the switch on, drops on 3D views are watched (once). The dragged
    feature's document is kept: a drop on another part's window makes that one the active document."""
    try:
        _state["src"] = App.ActiveDocument.Name if App.ActiveDocument is not None else None
    except Exception:
        _state["src"] = None
    if _state["filter"] is not None or not (enabled() or move_enabled()):
        return
    try:
        _G, _C, _QG, QtWidgets = _gui()
        app = QtWidgets.QApplication.instance()
        _state["filter"] = _make_filter()(app)
        app.installEventFilter(_state["filter"])
    except Exception as _fw_err:
        _fw_log("treedrag.py:arm", _fw_err)
