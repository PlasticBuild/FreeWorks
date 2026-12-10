# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: the annotation views in a part's Annotations folder (Notes Area, *Front, *Top, ... and the ones
inserted) are rows with their own shortcut menu:
- Activate (a standard view): the model turns to that view's orientation, square to its annotations;
- Hide / Show: with the folder's Enable Annotation View Visibility on, the view's annotations are hidden or
  shown together. Turning Enable Annotation View Visibility off shows every view's annotations again (the views
  hidden are remembered, and hidden again when it is turned back on).
- Insert Annotation View's Orientation also takes Selection: a plane or a planar face picked in the model. The
  view is named "Annotation View1", "Annotation View2"..., keeps the face's normal (SWAnnotationViewDirs on the
  Annotations group) and its Activate turns the model square to that face.
Before this the view rows had no menu at all (a right-click did nothing), and Enable Annotation View Visibility
was a tick that changed nothing.

Off by default until the PC check passes: Preferences parameter "AnnotationViewRows" (Mod/FreeWorks/MBD) = True.
install() (treevirtual calls it when it loads) wraps sketchblocktree.menu (the menu of a tree row that is not a
document object) and treevirtual._set_flag. The views hidden are kept on the Annotations group
(SWHiddenAnnotationViews), so they are saved with the part.
"""

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/MBD"
PARAM = "AnnotationViewRows"
HIDDEN = "SWHiddenAnnotationViews"
DIRS = "SWAnnotationViewDirs"           # on the Annotations group: "name|x,y,z" of each view made from a selection
ORIENT = {"*Front": "viewFront", "*Top": "viewTop", "*Right": "viewRight", "*Back": "viewRear",
          "*Bottom": "viewBottom", "*Left": "viewLeft"}

_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def enabled():
    try:
        return App.ParamGet(PARAM_GROUP).GetBool(PARAM, False)
    except Exception:
        return False


def is_view_row(node):
    """True for an annotation view's row (under the part's Annotations folder)."""
    parent = getattr(node, "parent", None)
    return getattr(node, "obj", None) is None and getattr(node, "src", None) is None and \
        parent is not None and getattr(parent, "text", None) == "Annotations" and bool(getattr(node, "text", ""))


def members(TV, doc, name):
    return [o for o in doc.Objects if TV.view_of(o) == name]


def hidden_views(TV, doc):
    g = TV._views_folder(doc)
    return [str(v) for v in (getattr(g, HIDDEN, []) or [])] if g is not None else []


def _store_hidden(TV, doc, names):
    g = TV._views_folder(doc, make=True)
    if HIDDEN not in g.PropertiesList:
        g.addProperty("App::PropertyStringList", HIDDEN, "Annotations", "Annotation views hidden")
        try:
            g.setEditorMode(HIDDEN, 2)
        except Exception as error:
            _fw_log("annotviewrows hidden prop", error)
    g.SWHiddenAnnotationViews = list(names)


def _show(objs, on):
    for o in objs:
        try:
            o.Visibility = bool(on)
        except Exception as error:
            _fw_log("annotviewrows visibility", error)


def visibility_on(TV, doc):
    return TV._flag(doc, TV.VIEW_VISIBILITY, False)


def set_view_hidden(TV, doc, name, hide):
    """The annotations of view name hidden (or shown), and the view remembered as hidden (or not)."""
    names = [n for n in hidden_views(TV, doc) if n != name] + ([name] if hide else [])
    doc.openTransaction("Hide Annotation View" if hide else "Show Annotation View")
    try:
        _store_hidden(TV, doc, names)
        _show(members(TV, doc, name), not hide)
    finally:
        doc.commitTransaction()
    doc.recompute()
    TV._trees_soon()


def custom_dirs(TV, doc):
    """{name: normal} of the annotation views made from a picked plane or face."""
    g = TV._views_folder(doc) if doc is not None else None
    out = {}
    for row in (getattr(g, DIRS, []) or []) if g is not None else []:
        name, _sep, xyz = str(row).rpartition("|")
        try:
            out[name] = App.Vector(*[float(c) for c in xyz.split(",")])
        except Exception as error:
            _fw_log("annotviewrows dirs", error)
    return out


def add_custom(TV, doc, normal):
    """A new annotation view looking square at a plane with this normal: its name ("Annotation View<n>")."""
    g = TV._views_folder(doc, make=True)
    if DIRS not in g.PropertiesList:
        g.addProperty("App::PropertyStringList", DIRS, "Annotations", "Annotation views made from a selection")
        try:
            g.setEditorMode(DIRS, 2)
        except Exception as error:
            _fw_log("annotviewrows dirs prop", error)
    have = set(custom_dirs(TV, doc)) | set(TV.inserted_views(doc))
    n = 1
    while "Annotation View%d" % n in have:
        n += 1
    name = "Annotation View%d" % n
    g.SWAnnotationViewDirs = list(getattr(g, DIRS, []) or []) + ["%s|%.9g,%.9g,%.9g" % (name, normal.x, normal.y,
                                                                                       normal.z)]
    return name


def plane_normal(obj, sub):
    """The normal of a picked planar face or a datum plane (global), else None."""
    try:
        if sub and str(sub).startswith("Face"):
            f = obj.Shape.getElement(str(sub))
            if f.Surface.TypeId != "Part::GeomPlane":
                return None
            u0, u1, v0, v1 = f.ParameterRange
            n = f.normalAt((u0 + u1) / 2, (v0 + v1) / 2)
            return App.Vector(n).normalize()
        if obj.TypeId in ("PartDesign::Plane", "App::Plane", "Part::DatumPlane"):
            pl = obj.getGlobalPlacement() if hasattr(obj, "getGlobalPlacement") else obj.Placement
            return pl.Rotation.multVec(App.Vector(0, 0, 1)).normalize()
    except Exception as error:
        _fw_log("annotviewrows plane", error)
    return None


def activate(name, view=None, TV=None, doc=None):
    """The model turned to the annotation view name: a standard view, or one made from a picked plane (square to
    it). False when it has no orientation (Notes Area, Unassigned Items)."""
    import FreeCADGui as Gui
    v = view or (Gui.ActiveDocument.ActiveView if Gui.ActiveDocument is not None else None)
    if v is None:
        return False
    how = ORIENT.get(name)
    if how is not None and hasattr(v, how):
        getattr(v, how)()
        return True
    n = custom_dirs(TV, doc or App.ActiveDocument).get(name) if TV is not None else None
    if n is None or not hasattr(v, "setCameraOrientation"):
        return False
    v.setCameraOrientation(App.Rotation(App.Vector(0, 0, 1), n))     # the camera looks down -Z: at the face
    return True


def entries(TV, doc, name):
    """[(key, label, run)] of an annotation view row's menu."""
    out = []
    if name in ORIENT or name in custom_dirs(TV, doc):
        out.append(("Activate", "Activate", lambda: activate(name, None, TV, doc)))
    if visibility_on(TV, doc):
        hid = name in hidden_views(TV, doc)
        out.append(("HideShow", "Show" if hid else "Hide", lambda: set_view_hidden(TV, doc, name, not hid)))
    return out


def menu(TV, node, pos, parent=None):
    from PySide import QtWidgets
    doc = App.ActiveDocument
    if doc is None:
        return False
    items = entries(TV, doc, node.text)
    if not items:
        return False
    m = QtWidgets.QMenu(parent)
    m.setObjectName("SWAnnotationViewRowMenu")
    for key, label, run in items:
        act = m.addAction(label)
        act.setObjectName("SWAnnotationView" + key)
        act.triggered.connect(lambda _c=False, r=run: r())
    m.exec_(pos) if hasattr(m, "exec_") else m.exec(pos)
    return True


def flag_changed(TV, doc, on):
    """Enable Annotation View Visibility turned on (the remembered views hidden again) or off (all shown)."""
    for name in hidden_views(TV, doc):
        _show(members(TV, doc, name), not on)
    doc.recompute()


def install(TV):
    if getattr(TV, "_fw_view_rows", False):
        return
    from . import sketchblocktree as SB
    menu0, flag0 = SB.menu, TV._set_flag

    def sb_menu(node, pos, parent=None, _menu0=menu0):
        if enabled() and is_view_row(node):
            try:
                if menu(TV, node, pos, parent):
                    return True
            except Exception as error:
                _fw_log("annotviewrows menu", error)
        return _menu0(node, pos, parent)

    def _set_flag(doc, row, on, _flag0=flag0):
        out = _flag0(doc, row, on)
        if row == TV.VIEW_VISIBILITY and doc is not None and (enabled() or hidden_views(TV, doc)):
            try:
                flag_changed(TV, doc, bool(on))
            except Exception as error:
                _fw_log("annotviewrows flag", error)
        return out
    SB.menu = sb_menu
    TV._set_flag = _set_flag
    try:
        selection_panel(TV)
    except Exception as error:
        _fw_log("annotviewrows panel install", error)
    TV._fw_view_rows = True


def selection_panel(TV):
    """Insert Annotation View's Orientation: Standard views, or Selection (a plane or planar face picked)."""
    P = TV.AnnotationViewPanel
    init0, add0, accept0 = P.__init__, P.addSelection, P.accept

    def __init__(self, doc, _init0=init0):
        _init0(self, doc)
        self._fw_normal = None
        if not enabled():
            return
        from PySide import QtWidgets as W
        box = self.form[0]
        lay = box.layout()
        self.sel = W.QRadioButton("Selection")
        self.sel.setObjectName("SWAnnotationViewSelection")
        self.sel.setToolTip("Pick a plane or a planar face: the view looks square at it")
        group = W.QButtonGroup(box)
        group.addButton(self.std)
        group.addButton(self.sel)
        self._fw_group = group
        lay.addWidget(self.sel)
        self.plane = W.QLabel("Pick a plane or a planar face")
        self.plane.setObjectName("SWAnnotationViewPlane")
        lay.addWidget(self.plane)

        def shown(*_):
            self.views.setVisible(self.std.isChecked())
            self.plane.setVisible(self.sel.isChecked())
        self.std.toggled.connect(shown)
        self.sel.toggled.connect(shown)
        shown()

    def addSelection(self, doc, name, sub, pnt, _add0=add0):
        if getattr(self, "sel", None) is not None and self.sel.isChecked() and doc == self.doc.Name:
            o = self.doc.getObject(name)
            n = plane_normal(o, sub) if o is not None else None
            if n is not None:
                self._fw_normal = n
                self.plane.setText("%s%s" % (o.Label, ("." + sub) if sub else ""))
                return None
        return _add0(self, doc, name, sub, pnt)

    def accept(self, _accept0=accept0):
        if getattr(self, "sel", None) is None or not self.sel.isChecked():
            return _accept0(self)
        if self._fw_normal is None:
            self.plane.setText("Pick a plane or a planar face first")
            return False
        self.doc.openTransaction("Annotation View")
        try:
            name = add_custom(TV, self.doc, self._fw_normal)
            TV.put_in_view(self.doc, name, self.items)
        finally:
            self.doc.commitTransaction()
        self._fw_made = name
        self._close()
        return True
    P.__init__, P.addSelection, P.accept = __init__, addSelection, accept
