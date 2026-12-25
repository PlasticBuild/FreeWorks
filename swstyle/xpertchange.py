# SPDX-License-Identifier: LGPL-2.1-or-later
"""xpertchange-050: FilletXpert's Change tab resizes and removes the fillets picked, not the whole feature.

SolidWorks' FilletXpert Change tab: pick fillet faces (Fillets to change), type a radius and Resize, or Remove.
Only the picked fillets change: FilletXpert moves them out of their feature into one of their own (Resize) or
takes their edges out of it (Remove), and the feature's other fillets stay as they were. FreeWorks' Change tab
acted on the whole fillet feature the picked face belonged to (filletxpert.py says so: "FreeCAD's fillet is one
feature for all its edges, so Resize and Remove act on the whole fillet feature"), so resizing one round of
Fillet1 resized every edge of Fillet1.

With this on, in FilletXpert > Change:
- a face of a FreeCAD fillet picked in the graphics area is one row of Fillets to change ("Fillet1: face 2
  (R 2mm)"); a second face of the same fillet is a second row, a face picked again leaves the list;
- Resize: the picked fillets' edges leave their feature and a new fillet right after it rounds them at the new
  radius (one Undo step, "Resize Fillets"); a feature whose every edge was picked is resized as before;
- Remove: the picked fillets' edges leave their feature (the feature goes when none are left), as before for a
  whole feature;
- features that picked the changed fillet's edges or faces are pointed at the same ones again (by where they are);
- a size picked under Existing Fillets, a fillet picked in the tree, and FreeWorks' own fillets (multi radius,
  setback) still change as a whole, as before;
- the right-click menu of Fillets to change (Delete, Clear Selections) works on the rows.

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/FilletXpertPerFace (bool; read at start-up).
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

PARAM = "FilletXpertPerFace"
FILLET = "PartDesign::Fillet"
ORIGINAL = {}               # filletxpert's own functions, as they were before install


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


def _fx():
    from . import filletxpert
    return filletxpert


# ---------------------------------------------------------------- which edge made a face
def _mid(edge):
    return edge.valueAt(0.5 * (edge.FirstParameter + edge.LastParameter))


def splittable(feature):
    """A FreeCAD fillet with named edges: one picked round can leave it."""
    try:
        base = feature.Base
        return feature.TypeId == FILLET and isinstance(base, tuple) and base[0] is not None and \
            [s for s in base[1] if s] and not getattr(feature, "UseAllEdges", False)
    except Exception:
        return False


def edge_for_face(feature, face):
    """The name, in feature.Base, of the edge whose fillet is face: the edge whose middle is nearest it."""
    import Part
    base, subs = feature.Base
    shape = base.Shape
    best = None
    for sub in subs:
        if not sub:
            continue
        try:
            edge = shape.getElement(sub)
            d = face.distToShape(Part.Vertex(_mid(edge)))[0]
        except Exception as _fw_err:
            _fw_log("xpertchange.py:edge", _fw_err)
            continue
        if best is None or d < best[0]:
            best = (d, sub)
    return best[1] if best else None


def _same_face(a, b):
    try:
        if a.isSame(b):
            return True
    except Exception as _fw_err:
        _fw_log("xpertchange.py:same", _fw_err)
    try:
        return (a.CenterOfMass - b.CenterOfMass).Length < 1e-6 and abs(a.Area - b.Area) < 1e-6
    except Exception:
        return False


# ---------------------------------------------------------------- the split
def _carry(old_shape, name, new_shape):
    return _fx()._carried(old_shape, name, new_shape)


def _repoint_children(feature, old_shape, target, skip=()):
    """Features that picked feature's edges or faces (child.Base = (feature, subs)) pick the same ones, by where
    they are, on target (feature itself after its edges changed, or the new fillet after it)."""
    for child in [o for o in feature.InList if o not in skip]:
        base = getattr(child, "Base", None)
        if not base or not isinstance(base, tuple) or base[0] is not feature:
            continue
        subs = []
        for sub in base[1]:
            name = sub.split(".")[-1] if sub else ""
            got = _carry(old_shape, name, target.Shape) if name and not name.startswith("?") else None    # lost stays lost
            subs.append(got or sub)
        try:
            child.Base = (target, subs)
        except Exception as _fw_err:
            _fw_log("xpertchange.py:repoint", _fw_err)


def split(feature, subs, radius=None):
    """Takes the edges subs out of the fillet feature; with radius, a new fillet right after it rounds them at that
    radius (returned). Every edge picked: the whole feature is resized (radius) or deleted."""
    doc = feature.Document
    base, all_subs = feature.Base
    picked = [s for s in all_subs if s in subs]
    keep = [s for s in all_subs if s and s not in subs]
    if not picked:
        return None
    if not keep:
        if radius is None:
            _fx().delete_fillet(feature)
            return None
        feature.Radius = radius
        return feature
    body = feature.getParentGeoFeatureGroup()
    old_shape = feature.Shape.copy()
    feature.Base = (base, keep)
    doc.recompute()
    if radius is None:
        _repoint_children(feature, old_shape, feature)
        return None
    names = []
    for sub in picked:
        got = _carry(base.Shape, sub, feature.Shape)
        if got is None:
            raise RuntimeError("the edge %s could not be found again after it left %s" % (sub, feature.Label))
        names.append(got)
    new = doc.addObject(FILLET, "Fillet")
    body.insertObject(new, feature, True)        # right after it
    new.BaseFeature = feature
    new.Base = (feature, names)
    new.Radius = radius
    was_tip = body.Tip is feature
    for child in [o for o in feature.InList if o is not new]:
        if getattr(child, "BaseFeature", None) is feature:
            child.BaseFeature = new
    if was_tip:
        body.Tip = new
    try:
        from . import filletpm
        new.Label = filletpm._next_label(doc, "Fillet", new)
    except Exception as _fw_err:
        _fw_log("xpertchange.py:label", _fw_err)
    doc.recompute()
    _repoint_children(feature, old_shape, new, skip=(new,))
    try:
        feature.ViewObject.Visibility = False
        new.ViewObject.Visibility = True
    except Exception as _fw_err:
        _fw_log("xpertchange.py:show", _fw_err)
    return new


def grouped(faces):
    """{feature: [edge names]} of the picked fillet faces."""
    out = {}
    for feature, face in faces:
        sub = edge_for_face(feature, face)
        if sub is not None and sub not in out.setdefault(feature, []):
            out[feature].append(sub)
    return out


# ---------------------------------------------------------------- the Change tab
def faces_of(panel):
    rows = getattr(panel, "fw_faces", None)
    if rows is None:
        rows = panel.fw_faces = []
    alive = []
    for feature, face in rows:
        try:
            feature.Name
            if feature.Document.getObject(feature.Name) is feature:
                alive.append((feature, face))
        except Exception:
            continue
    rows[:] = alive
    return rows


def picked(panel, obj, sub):
    fx = _fx()
    if fx.mode(panel) != "change" or not (sub or "").startswith("Face"):
        return ORIGINAL["picked"](panel, obj, sub)
    from . import refplane
    o, s = refplane.resolve(obj, sub or "")
    try:
        from . import contextbar
        owner = contextbar.owner_feature(o, s)
    except Exception:
        owner = None
    if not splittable(owner) or not s.startswith("Face"):
        return ORIGINAL["picked"](panel, obj, sub)
    try:
        face = o.Shape.getElement(s).copy()
    except Exception as _fw_err:
        _fw_log("xpertchange.py:face", _fw_err)
        return ORIGINAL["picked"](panel, obj, sub)
    rows = faces_of(panel)
    hit = next((i for i, (f, g) in enumerate(rows) if f is owner and _same_face(g, face)), None)
    if hit is not None:
        del rows[hit]
    else:
        rows.append((owner, face))
        panel.change_radius.setValue(owner.Radius.Value)
    fx._fill_change(panel)
    return True


def fill_change(panel):
    ORIGINAL["fill_change"](panel)
    rows = faces_of(panel)
    if not rows:
        return
    numbers = {}
    edges = []
    for f in panel.changing:
        try:
            from . import filletpm
            edges += [e for face in filletpm.new_faces(f.Base[0].Shape, f.Shape) for e in face.Edges]
        except Exception as _fw_err:
            _fw_log("xpertchange.py:whole edges", _fw_err)
    for feature, face in rows:
        numbers[feature.Name] = numbers.get(feature.Name, 0) + 1
        from . import filletpm
        panel.change_list.addItem("%s: face %d (R %smm)" % (feature.Label, numbers[feature.Name],
                                                            filletpm._number(feature.Radius.Value)))
        edges += list(face.Edges)
    try:
        panel.overlay.show_picks(edges)
    except Exception as _fw_err:
        _fw_log("xpertchange.py:overlay", _fw_err)


def _work(panel, radius):
    """The Resize / Remove work: whole features as before, picked faces split out."""
    fx = _fx()
    whole = list(panel.changing)
    parts = {f: subs for f, subs in grouped(faces_of(panel)).items() if f not in whole}

    def work():
        for f in whole:
            if radius is None:
                fx.delete_fillet(f)
            else:
                f.Radius = radius
        for f, subs in parts.items():
            split(f, subs, radius)
    return work


def resize(panel):
    fx = _fx()
    if not faces_of(panel):
        return ORIGINAL["resize"](panel)
    work = _work(panel, panel.change_radius.value())
    panel.fw_faces = []
    fx._commit_and_reopen(panel, "Resize Fillets", work)


def remove(panel):
    fx = _fx()
    if not faces_of(panel):
        return ORIGINAL["remove"](panel)
    work = _work(panel, None)
    panel.fw_faces = []
    fx._commit_and_reopen(panel, "Remove Fillets", work)


def proxy_clear(self):
    self.panel.fw_faces = []
    ORIGINAL["clear"](self)


def proxy_remove(self, row):
    whole = len(self.panel.changing)
    if row < whole:
        return ORIGINAL["remove_item"](self, row)
    rows = faces_of(self.panel)
    if 0 <= row - whole < len(rows):
        del rows[row - whole]
    _fx()._fill_change(self.panel)


def install():
    """startup: FilletXpert's Change tab works per picked fillet (switch on)."""
    if not enabled():
        return False
    fx = _fx()
    if getattr(fx.picked, "_fw_xpertchange", False):
        return True
    ORIGINAL.update(picked=fx.picked, fill_change=fx._fill_change, resize=fx.resize_fillets,
                    remove=fx.remove_fillets, clear=fx._ChangeProxy.clear_items,
                    remove_item=fx._ChangeProxy.remove_item)
    for fn in (picked, fill_change, resize, remove):
        fn._fw_xpertchange = True
    fx.picked, fx._fill_change = picked, fill_change
    fx.resize_fillets, fx.remove_fillets = resize, remove
    fx._ChangeProxy.clear_items, fx._ChangeProxy.remove_item = proxy_clear, proxy_remove
    return True
