# SPDX-License-Identifier: LGPL-2.1-or-later
"""How SolidWorks' Plane PropertyManager looks while it works (refplane.py does the planes):

* reference names as SolidWorks gives them: Point1@Sketch4, Arc1@Sketch4, Line2@Sketch1 for sketch
  entities, Face<1>, Edge<1>, Vertex<1> for model ones, a plane or axis by its name;
* the Message bar turns green with "Fully defined";
* each reference is drawn in its box's colour (blue, pink, purple) in the graphics area;
* while the plane is not yet defined, a yellow outline shows where it would go, with a blue arrow
  for its normal; once it is defined, the plane shows see-through blue-grey;
* the constraint buttons come in SolidWorks' order for the kind of reference, "Set origin on curve"
  right under Perpendicular.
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
import FreeCADGui as Gui

BOX_COLOURS = ((0x50, 0xa8, 0xff), (0xf5, 0x7e, 0xc0), (0x7f, 0x00, 0xfc))   # the boxes' strips
DONE_CSS = "background: #80ff80; border: 1px solid #80ff80;"
PREVIEW_COLOUR = (0.55, 0.64, 0.75)          # SolidWorks' defined plane preview: see-through blue-grey
PREVIEW_TRANSPARENCY = 45
OUTLINE = (1.0, 0.92, 0.0)                    # not yet defined: a yellow outline
ARROW = (0.0, 0.25, 1.0)
# SolidWorks 2024 read (88), Insert > Reference Geometry > Plane on a top face: light-blue see-through
# plane (157,191,226 over the white background), thin blue edge, a dark-blue arrow up from its middle,
# and the picked face filled in its picked blue. Switch Mod/FreeWorks RefPlanePreviewSW (default on).
SW_PREVIEW_COLOUR = (135 / 255.0, 178 / 255.0, 222 / 255.0)
SW_PREVIEW_TRANSPARENCY = 24
SW_PREVIEW_EDGE = (50 / 255.0, 135 / 255.0, 225 / 255.0)
SW_ARROW = (2 / 255.0, 0.0, 205 / 255.0)
SW_FACE_FRONT, SW_FACE_RIGHT, SW_FACE_TOP = (0, 147, 253), (0, 174, 255), (34, 225, 254)


def sw_preview():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("RefPlanePreviewSW", True)
    except Exception:
        return True


SW_PLANE_MARGIN = 0.055   # SolidWorks 2024 read 88: the plane is about 1.11 times the face across


def sw_plane_drawn():
    """Switch Mod/FreeWorks RefPlaneOwnOutlineSW (default on, with RefPlanePreviewSW)."""
    if not sw_preview():
        return False
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("RefPlaneOwnOutlineSW", True)
    except Exception:
        return True


def _preview_look():
    if sw_preview():
        return SW_PREVIEW_COLOUR, SW_PREVIEW_TRANSPARENCY
    return PREVIEW_COLOUR, PREVIEW_TRANSPARENCY


def _face_tone(normal):
    """The picked blue SolidWorks gives a face by the way it faces on the part (front, right, top)."""
    nx, nz = max(0.0, normal.x), max(0.0, normal.z)
    return tuple(min(255.0, f + nx * (r - f) + nz * (t - f)) / 255.0
                 for f, r, t in zip(SW_FACE_FRONT, SW_FACE_RIGHT, SW_FACE_TOP))


# --------------------------------------------------------------------------- names
def _is_sketch(obj):
    try:
        return obj.isDerivedFrom("Sketcher::SketchObject")
    except Exception:
        return False


def _sketch_name(sketch, sub):
    """A pick on a closed sketch names its shape's EdgeN / VertexN: matched to the sketch's own
    geometry by place (the shape's numbering need not follow the geometry's)."""
    import Part
    from . import relationspm
    names = relationspm._entity_names(sketch.Geometry)
    inv = sketch.Placement.inverse()
    if sub.startswith("Edge"):
        k = int(sub[4:]) - 1
        e = sketch.Shape.Edges[k]
        mid = Part.Vertex(inv.multVec(e.valueAt((e.FirstParameter + e.LastParameter) / 2.0)))
        for g, geo in enumerate(sketch.Geometry):
            try:
                if sketch.getConstruction(g) or type(geo).__name__ == "Point":
                    continue
                ge = geo.toShape()
                if abs(ge.Length - e.Length) < 1e-6 and ge.distToShape(mid)[0] < 1e-6:
                    return names[g]
            except Exception:
                continue
        return "Edge%d" % (k + 1)
    if sub.startswith("Vertex"):
        k = int(sub[6:]) - 1
        p = inv.multVec(sketch.Shape.Vertexes[k].Point)
        for g, geo in enumerate(sketch.Geometry):
            if type(geo).__name__ == "Point" and (App.Vector(geo.X, geo.Y, geo.Z) - p).Length < 1e-6:
                return names[g]
        return "Point%d" % (k + 1)
    return sub


def sw_label(obj, sub, before=()):
    """(obj, sub) as SolidWorks writes it in a selection box: Arc1@Sketch4, Point1@Sketch4,
    Face<n> / Edge<n> / Vertex<n> for the model (n counts the box's earlier picks of that kind),
    a plane, axis or feature by its name. before: the (obj, sub) picked earlier."""
    sub = sub or ""
    try:
        if sub and _is_sketch(obj):
            name = _sketch_name(obj, sub)
            return name if "@" in name else "%s@%s" % (name, obj.Label)
        for kind in ("Face", "Edge", "Vertex"):
            if sub.split(".")[-1].startswith(kind):
                n = 1 + sum(1 for o, s in before if (s or "").split(".")[-1].startswith(kind) and not _is_sketch(o))
                return "%s<%d>" % (kind, n) if "." not in sub else "%s<%d>@%s" % (kind, n, obj.Label)
    except Exception as _fw_err:
        _fw_log("refplanelook.py:name", _fw_err)
    from . import refplane
    return refplane.name_of(obj, sub)


def sw_name(ref, refs):
    """A Plane reference box's text: model picks count across the three boxes."""
    before = []
    for r in refs:
        if r is ref:
            break
        if r is not None:
            before.append((r.obj, r.sub))
    return sw_label(ref.obj, ref.sub, before)


def sw_labels(pairs):
    """The texts of one selection list, in pick order."""
    out = []
    for i, (o, s) in enumerate(pairs):
        out.append(sw_label(o, s, pairs[:i]))
    return out


# --------------------------------------------------------------------------- buttons in order
def order(box, offered, curve):
    """The offered constraint buttons first, in the order given, "Set origin on curve" right
    under Perpendicular for a curve."""
    key = (tuple(offered), bool(curve))
    if getattr(box, "_fw_order", None) == key:
        return
    lay = box.layout()
    widgets = [box.buttons[k] for k in offered if k in box.buttons]
    widgets += [b for k, b in box.buttons.items() if k not in offered]
    for w in widgets + [box.on_curve]:
        lay.removeWidget(w)
    at = 1                                  # under the pick box
    for w in widgets:
        lay.insertWidget(at, w)
        at += 1
        if curve and w is box.buttons.get("Perpendicular"):
            lay.insertWidget(at, box.on_curve)
            at += 1
    if not curve:
        lay.addWidget(box.on_curve)
    box._fw_order = key


# --------------------------------------------------------------------------- the message
def paint_label(label, done):
    """The Message box holding label: SolidWorks' green bar when done, the plain box otherwise."""
    try:
        if done:
            label.setStyleSheet("QLabel { color: #000000; border: none; background: transparent; }")
        w = label.parentWidget()
        while w is not None and w.property("swMessage") is None:
            w = w.parentWidget()
            if w is not None and w.inherits("Gui::TaskView::TaskView"):
                w = None
        if w is not None:
            want = ("*[swMessage] { %s }" % DONE_CSS) if done else ""
            if w.styleSheet() != want:
                w.setStyleSheet(want)
    except RuntimeError:
        return
    except Exception as _fw_err:
        _fw_log("refplanelook.py:message", _fw_err)


def paint_message(panel):
    """Green bar for "Fully defined", the plain message box otherwise."""
    paint_label(panel.message, bool(panel.ok))


def paint_later(label, state):
    """The PropertyManager dresses its Message box after the page opens: paint again then, as the
    page stands at that moment (state() -> done)."""
    from PySide import QtCore

    def go():
        if _alive(label):
            try:
                paint_label(label, bool(state()))
            except RuntimeError:
                return
    for ms in (0, 250, 800):
        QtCore.QTimer.singleShot(ms, go)


def _alive(w):
    try:
        import shiboken6 as shiboken
    except ImportError:
        try:
            import shiboken2 as shiboken
        except ImportError:
            return True
    try:
        return shiboken.isValid(w)
    except Exception:
        return False


# --------------------------------------------------------------------------- plane colours
def colour_planes(panel):
    """The planes being made show see-through blue-grey while the PropertyManager is open."""
    kept = panel.__dict__.setdefault("_fw_colours", {})
    for pl in panel.planes:
        try:
            vo = pl.ViewObject
            if vo is None or not hasattr(vo, "ShapeColor"):
                continue
            colour, transparency = _preview_look()
            if panel.__dict__.get("_fw_own_plane"):
                transparency = 100          # our own plane is drawn instead (just past the face, thin edge)
            if pl.Name not in kept:
                kept[pl.Name] = (tuple(vo.ShapeColor), int(getattr(vo, "Transparency", 0)),
                                 tuple(vo.LineColor) if hasattr(vo, "LineColor") else None)
            if tuple(round(c, 3) for c in vo.ShapeColor[:3]) != tuple(round(c, 3) for c in colour):
                vo.ShapeColor = colour
            if getattr(vo, "Transparency", None) is not None and vo.Transparency != transparency:
                vo.Transparency = transparency
            if sw_preview() and hasattr(vo, "LineColor") and \
                    tuple(round(c, 3) for c in vo.LineColor[:3]) != tuple(round(c, 3) for c in SW_PREVIEW_EDGE):
                vo.LineColor = SW_PREVIEW_EDGE
        except Exception as _fw_err:
            _fw_log("refplanelook.py:colour", _fw_err)


def restore_planes(panel):
    """The plane kept keeps its usual look."""
    kept = panel.__dict__.get("_fw_colours", {})
    for pl in panel.planes:
        try:
            if pl.Name in kept:
                colour, transparency = kept[pl.Name][:2]
                line = kept[pl.Name][2] if len(kept[pl.Name]) > 2 else None
                pl.ViewObject.ShapeColor = colour
                pl.ViewObject.Transparency = transparency
                if line is not None and hasattr(pl.ViewObject, "LineColor"):
                    pl.ViewObject.LineColor = line
        except Exception as _fw_err:
            _fw_log("refplanelook.py:restore", _fw_err)
    kept.clear()


# --------------------------------------------------------------------------- the overlay
def global_shape(obj, sub):
    import Part
    s = Part.getShape(obj, sub or "", needSubElement=bool(sub), transform=True)
    owner = obj.getParentGeoFeatureGroup()
    if owner is not None:
        s = s.copy()
        s.transformShape(owner.getGlobalPlacement().toMatrix())
    return s


def _view():
    try:
        return Gui.ActiveDocument.ActiveView
    except Exception:
        return None


def _model_size(doc):
    box = App.BoundBox()
    for o in doc.Objects:
        try:
            if o.isDerivedFrom("PartDesign::Body") or o.isDerivedFrom("Part::Feature") and o.getParentGeoFeatureGroup() is None:
                s = o.Shape
                if not s.isNull():
                    box.add(s.BoundBox)
        except Exception:
            continue
    return max(20.0, (box.DiagonalLength if box.isValid() else 0.0) * 0.35)


def _anchor_and_normal(ref, view):
    """Where an under-defined plane would sit, and which way it would face."""
    s = global_shape(ref.obj, ref.sub)
    try:
        toward = -App.Vector(*view.getViewDirection()) if view is not None else App.Vector(0, 0, 1)
    except Exception:
        toward = App.Vector(0, 0, 1)
    if toward.Length < 1e-12:
        toward = App.Vector(0, 0, 1)
    toward.normalize()
    if s.ShapeType == "Vertex":
        return s.Point, toward
    if s.ShapeType == "Edge":
        mid = s.valueAt((s.FirstParameter + s.LastParameter) / 2.0)
        d = s.tangentAt((s.FirstParameter + s.LastParameter) / 2.0)
        n = d.cross(toward).cross(d)
        if n.Length < 1e-9:
            n = toward
        return mid, n.normalize()
    f = s.Faces[0] if s.Faces else None
    if f is not None:
        u0, u1, v0, v1 = f.ParameterRange
        uv = ((u0 + u1) / 2.0, (v0 + v1) / 2.0)
        return f.valueAt(*uv), f.normalAt(*uv)
    return s.BoundBox.Center, toward


class Overlay:
    """Coin drawing over the view: references in their box colour, the under-defined plane."""

    def __init__(self):
        self.root = None
        self.graph = None
        self.under = None        # drawn with the model (not over it): the picked face's fill

    def _attach(self):
        if self.root is not None:
            return True
        view = _view()
        if view is None:
            return False
        from pivy import coin
        self.root = coin.SoAnnotation()          # drawn over the model, as SolidWorks shows them
        self.root.setName("FwPlaneRefs")
        self.graph = view.getSceneGraph()
        self.under = coin.SoSeparator()
        self.under.setName("FwPlaneRefFaces")
        self.graph.addChild(self.under)
        self.graph.addChild(self.root)
        return True

    def clear(self):
        if self.root is not None:
            self.root.removeAllChildren()
        if self.under is not None:
            self.under.removeAllChildren()

    def detach(self):
        try:
            if self.graph is not None:
                for node in (self.root, self.under):
                    if node is not None:
                        self.graph.removeChild(node)
        except Exception as _fw_err:
            _fw_log("refplanelook.py:detach", _fw_err)
        self.root = self.graph = self.under = None

    def face_fill(self, ref):
        """SolidWorks fills a picked face in its picked blue; the see-through plane shows over it."""
        from pivy import coin
        s = global_shape(ref.obj, ref.sub)
        for f in s.Faces[:20]:
            try:
                u0, u1, v0, v1 = f.ParameterRange
                n = f.normalAt((u0 + u1) / 2.0, (v0 + v1) / 2.0)
                pts, tris = f.tessellate(max(0.01, f.BoundBox.DiagonalLength / 200.0))
            except Exception as _fw_err:
                _fw_log("refplanelook.py:face_fill", _fw_err)
                continue
            if not tris:
                continue
            sep = coin.SoSeparator()
            lm = coin.SoLightModel()
            lm.model = coin.SoLightModel.BASE_COLOR
            m = coin.SoBaseColor()
            m.rgb.setValue(*_face_tone(n))
            off = coin.SoPolygonOffset()             # on the face, ahead of it in depth
            off.factor = -2.0
            off.units = -2.0
            co = coin.SoCoordinate3()
            co.point.setValues(0, len(pts), [tuple(p) for p in pts])
            fs = coin.SoIndexedFaceSet()
            idx = []
            for a, b, c in tris:
                idx += [a, b, c, -1]
            fs.coordIndex.setValues(0, len(idx), idx)
            for x in (lm, m, off, co, fs):
                sep.addChild(x)
            self.under.addChild(sep)

    def own_plane(self, plane, face_ref):
        """SolidWorks' plane preview: a see-through light-blue rectangle just past the picked face,
        with a thin blue edge. Returns True when drawn (FreeCAD's own plane is then kept see-through)."""
        from pivy import coin
        try:
            pl = plane.getGlobalPlacement() if hasattr(plane, "getGlobalPlacement") else plane.Placement
        except Exception:
            pl = plane.Placement
        rot = pl.Rotation
        n = rot.multVec(App.Vector(0, 0, 1))
        u = rot.multVec(App.Vector(1, 0, 0))
        v = rot.multVec(App.Vector(0, 1, 0))
        s = global_shape(face_ref.obj, face_ref.sub)
        pts = []
        for e in s.Edges[:200]:
            try:
                pts += e.discretize(Deflection=max(1e-3, e.Length / 100.0))
            except Exception:
                pts += [x.Point for x in e.Vertexes]
        if len(pts) < 3:
            return False
        us = [(p - pl.Base).dot(u) for p in pts]
        vs = [(p - pl.Base).dot(v) for p in pts]
        u0, u1, v0, v1 = min(us), max(us), min(vs), max(vs)
        grow = max(u1 - u0, v1 - v0) * SW_PLANE_MARGIN
        if max(u1 - u0, v1 - v0) < 1e-6:
            return False
        u0, u1, v0, v1 = u0 - grow, u1 + grow, v0 - grow, v1 + grow
        corners = [pl.Base + u * a + v * b for a, b in ((u0, v0), (u1, v0), (u1, v1), (u0, v1))]
        sep = coin.SoSeparator()
        sep.setName("FwPlaneSW")
        lm = coin.SoLightModel()
        lm.model = coin.SoLightModel.BASE_COLOR
        mat = coin.SoMaterial()
        mat.diffuseColor.setValue(*SW_PREVIEW_COLOUR)
        mat.transparency.setValue(SW_PREVIEW_TRANSPARENCY / 100.0)
        co = coin.SoCoordinate3()
        co.point.setValues(0, 4, [tuple(c) for c in corners])
        fs = coin.SoFaceSet()
        fs.numVertices.setValue(4)
        hints = coin.SoShapeHints()
        hints.vertexOrdering = coin.SoShapeHints.UNKNOWN_ORDERING
        for x in (lm, hints, mat, co, fs):
            sep.addChild(x)
        edge = coin.SoSeparator()
        em = coin.SoBaseColor()
        em.rgb.setValue(*SW_PREVIEW_EDGE)
        st = coin.SoDrawStyle()
        st.lineWidth = 1
        eco = coin.SoCoordinate3()
        ring = corners + [corners[0]]
        eco.point.setValues(0, 5, [tuple(c) for c in ring])
        ls = coin.SoLineSet()
        ls.numVertices.setValue(5)
        for x in (em, st, eco, ls):
            edge.addChild(x)
        sep.addChild(edge)
        self.under.addChild(sep)
        return True

    def plane_arrow(self, plane, near=None):
        """SolidWorks' dark-blue arrow standing up from the middle of the plane being made."""
        from pivy import coin
        try:
            pl = plane.getGlobalPlacement() if hasattr(plane, "getGlobalPlacement") else plane.Placement
        except Exception:
            pl = plane.Placement
        normal = pl.Rotation.multVec(App.Vector(0, 0, 1))
        try:
            size = max(float(plane.Length), float(plane.Width))
        except Exception:
            size = _model_size(plane.Document)
        centre = pl.Base
        if near is not None:             # over the middle of the first reference, on the plane
            centre = near - normal * (near - pl.Base).dot(normal)
        shaft = size * 0.09
        head_len, head_r = size * 0.05, size * 0.022
        sep = coin.SoSeparator()
        lm = coin.SoLightModel()
        lm.model = coin.SoLightModel.BASE_COLOR
        sep.addChild(lm)
        m = coin.SoBaseColor()
        m.rgb.setValue(*SW_ARROW)
        st = coin.SoDrawStyle()
        st.lineWidth = 4
        co = coin.SoCoordinate3()
        tip = centre + normal * shaft
        co.point.setValues(0, 2, [tuple(centre), tuple(tip)])
        ls = coin.SoLineSet()
        ls.numVertices.setValue(2)
        for x in (m, st, co, ls):
            sep.addChild(x)
        cone = coin.SoSeparator()
        tr = coin.SoTransform()
        rot = App.Rotation(App.Vector(0, 1, 0), normal)       # SoCone points along +Y
        tr.rotation.setValue(*rot.Q)
        tr.translation.setValue(*(tip + normal * head_len * 0.5))
        c = coin.SoCone()
        c.bottomRadius = head_r
        c.height = head_len
        for x in (tr, c):
            cone.addChild(x)
        sep.addChild(cone)
        self.root.addChild(sep)

    def _lines(self, segs, colour, width):
        from pivy import coin
        sep = coin.SoSeparator()
        m = coin.SoBaseColor()
        m.rgb.setValue(*colour)
        st = coin.SoDrawStyle()
        st.lineWidth = width
        co = coin.SoCoordinate3()
        pts = [tuple(p) for seg in segs for p in seg]
        co.point.setValues(0, len(pts), pts)
        ls = coin.SoLineSet()
        ls.numVertices.setValues(0, len(segs), [len(seg) for seg in segs])
        for x in (m, st, co, ls):
            sep.addChild(x)
        self.root.addChild(sep)

    def _points(self, pts, colour, size):
        from pivy import coin
        sep = coin.SoSeparator()
        m = coin.SoBaseColor()
        m.rgb.setValue(*colour)
        st = coin.SoDrawStyle()
        st.pointSize = size
        co = coin.SoCoordinate3()
        co.point.setValues(0, len(pts), [tuple(p) for p in pts])
        ps = coin.SoPointSet()
        for x in (m, st, co, ps):
            sep.addChild(x)
        self.root.addChild(sep)

    def reference(self, ref, colour):
        s = global_shape(ref.obj, ref.sub)
        c = tuple(v / 255.0 for v in colour)
        if s.ShapeType == "Vertex":
            self._points([s.Point], c, 9)
            return
        edges = s.Edges if s.ShapeType != "Edge" else [s]
        segs = []
        for e in edges[:200]:
            try:
                pts = e.discretize(Deflection=max(1e-3, e.Length / 200.0))
            except Exception:
                pts = [v.Point for v in e.Vertexes]
            if len(pts) >= 2:
                segs.append(pts)
        if segs:
            self._lines(segs, c, 3)

    def outline(self, centre, normal, size):
        """The yellow outline of a plane still waiting for references, with its blue normal."""
        x = App.Vector(1, 0, 0) if abs(normal.x) < 0.9 else App.Vector(0, 1, 0)
        u = normal.cross(x).normalize()
        v = normal.cross(u).normalize()
        h, w = size * 0.5, size * 0.35
        rect = [centre + u * h + v * w, centre - u * h + v * w, centre - u * h - v * w,
                centre + u * h - v * w, centre + u * h + v * w]
        self._lines([rect], OUTLINE, 2)
        tip = centre + normal * size * 0.12
        head = size * 0.03
        self._lines([[centre, tip], [tip, tip - normal * head * 1.6 + u * head],
                     [tip, tip - normal * head * 1.6 - u * head]], ARROW, 3)

    def show(self, panel):
        if not self._attach():
            return
        self.clear()
        sw = sw_preview()
        first = next((r for r in panel.refs if r is not None), None)
        for i, r in enumerate(panel.refs):
            if r is None:
                continue
            try:
                self.reference(r, BOX_COLOURS[i])
                if sw and (r.sub or "").split(".")[-1].startswith("Face"):
                    self.face_fill(r)
            except Exception as _fw_err:
                _fw_log("refplanelook.py:reference", _fw_err)
        if not (sw and panel.ok) and panel.__dict__.get("_fw_own_plane"):
            panel.__dict__["_fw_own_plane"] = False          # FreeCAD's own plane shows again
            colour_planes(panel)
        if sw and panel.ok:
            near = None
            if first is not None:
                try:
                    near = global_shape(first.obj, first.sub).BoundBox.Center
                except Exception:
                    near = None
            drawn = False
            face_ref = first if first is not None and (first.sub or "").split(".")[-1].startswith("Face") else None
            for pl in getattr(panel, "planes", [])[:1]:
                if face_ref is not None and sw_plane_drawn():
                    try:
                        drawn = self.own_plane(pl, face_ref)
                    except Exception as _fw_err:
                        _fw_log("refplanelook.py:own_plane", _fw_err)
                try:
                    self.plane_arrow(pl, near)
                except Exception as _fw_err:
                    _fw_log("refplanelook.py:arrow", _fw_err)
            panel.__dict__["_fw_own_plane"] = drawn
            if drawn:
                colour_planes(panel)
        first = next((r for r in panel.refs if r is not None), None)
        if first is not None and not panel.ok:
            try:
                centre, normal = _anchor_and_normal(first, _view())
                self.outline(centre, normal, _model_size(panel.doc))
            except Exception as _fw_err:
                _fw_log("refplanelook.py:outline", _fw_err)


def _close_with_page(panel):
    """The overlay goes with the page however the page closes (also a closeDialog from elsewhere)."""
    if panel.__dict__.get("_fw_close_hooked") or not sw_preview():
        return
    forms = panel.form if isinstance(panel.form, (list, tuple)) else [panel.form]
    if not forms:
        return
    try:
        forms[0].destroyed.connect(lambda *_a, _p=panel: close(_p))
        panel.__dict__["_fw_close_hooked"] = True
    except Exception as _fw_err:
        _fw_log("refplanelook.py:close-hook", _fw_err)


def after_update(panel):
    paint_message(panel)
    paint_later(panel.message, lambda: panel.ok)
    colour_planes(panel)
    _close_with_page(panel)
    ov = panel.__dict__.setdefault("_fw_overlay", Overlay())
    try:
        ov.show(panel)
    except Exception as _fw_err:
        _fw_log("refplanelook.py:overlay", _fw_err)


def close(panel):
    ov = panel.__dict__.get("_fw_overlay")
    if ov is not None:
        ov.detach()
