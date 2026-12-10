# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Smart Explode Lines PropertyManager and feature (an exploded view's right-click > Smart Explode Lines).

The PM lists the components the exploded view moved (Components to connect: all of them at first; untick one to
leave it out) and the Reference Point each line starts from: Bounding box center, Component origin or Select
point (click a point on a component in the graphics area for its line). OK makes Smart Explode Lines1 under the
exploded view: one dash-dot line from each component back to where it sits collapsed. The lines are a feature,
not a sketch: they are made again each time the view explodes, so a step edited or added moves them with the
components. Right-click it: Edit Feature (the PM again) or Dissolve Smart Explode Lines (it becomes a plain
explode line sketch, 3DExplode1, whose lines no longer follow new steps).

Off by default until the PC check passes: Preferences parameter "SmartExplodeLinesPM" (FreeWorks params) = True.
With it off, Smart Explode Lines adds the lines straight into an explode line sketch, as before.
"""

import json

import FreeCAD as App

PARAM = "SmartExplodeLinesPM"
SMART_PROP = "FwSmartLines"
REFS = ("Bounding box center", "Component origin", "Select point")
LABEL = "Smart Explode Lines"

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
        from . import paths
        return paths.params().GetBool(PARAM, False)
    except Exception:
        return False


def _el():
    from . import asmexplines
    return asmexplines


def _ax():
    from . import asmexplode
    return asmexplode


def is_smart(obj):
    return obj is not None and bool(getattr(obj, SMART_PROP, False))


def smart_objects(asm, view=None):
    return [o for o in _el().sketches(asm, view) if is_smart(o)]


# ----------------------------------------------------------------------------- the lines
def moved(asm, view):
    """[component] the exploded view moved away from where it sits collapsed (the view exploded now)."""
    ax = _ax()
    base = dict(zip(view.FwBaseNames, view.FwBasePlacements))
    out = []
    for comp in ac_components(asm):
        before = base.get(comp.Name)
        if before is None:
            continue
        if (ax.gplacement(comp).Base - ax._frame(comp).multiply(before).Base).Length > 1e-6:
            out.append(comp)
    return out


def ac_components(asm):
    from . import asmcore as ac
    return ac.components(asm)


def _bbox_centre(comp):
    ax = _ax()
    try:
        return ax.gcentre(comp)
    except Exception:
        return ax.gplacement(comp).Base


def ref_point(comp, ref, picked=None):
    """The line's start on comp, in comp's own frame (it follows comp as the steps move it)."""
    ax = _ax()
    inv = ax.gplacement(comp).inverse()
    if ref == "Component origin":
        return App.Vector(0, 0, 0)
    if ref == "Select point" and picked is not None:
        return App.Vector(*picked)
    return inv.multVec(_bbox_centre(comp))          # Bounding box center (and Select point not yet picked)


def lines_for(asm, view, names=None, ref=REFS[0], points=None):
    """[json line] for the components named (None: every moved one), each from its reference point back to
    where that point sits collapsed."""
    ax = _ax()
    base = dict(zip(view.FwBaseNames, view.FwBasePlacements))
    points = points or {}
    out = []
    for comp in moved(asm, view):
        if names is not None and comp.Name not in names:
            continue
        local = ref_point(comp, ref, points.get(comp.Name))
        collapsed = ax._frame(comp).multiply(base[comp.Name])
        e1 = {"comp": comp.Name, "p": list(local)}
        e2 = {"comp": "", "p": list(collapsed.multVec(local))}
        out.append(json.dumps([e1, e2, False]))
    return out


def _settings(obj):
    try:
        return json.loads(obj.SmartSettings or "{}")
    except Exception:
        return {}


def rebuild(obj):
    """Makes the feature's lines again from where the components are now (its view exploded)."""
    el, ax = _el(), _ax()
    asm, view = el.assembly(obj), el.view_of(obj)
    if asm is None or view is None or not ax.is_exploded(view):
        return False
    s = _settings(obj)
    names = s.get("components")
    obj.Lines = lines_for(asm, view, set(names) if names is not None else None, s.get("ref") or REFS[0],
                          s.get("points") or {})
    obj.recompute()
    return True


def make(asm, view, names=None, ref=REFS[0], points=None):
    el = _el()
    obj = el.make(asm, view)
    obj.addProperty("App::PropertyBool", SMART_PROP, "FreeCAD", "Smart Explode Lines")
    obj.setEditorMode(SMART_PROP, 2)
    obj.addProperty("App::PropertyString", "SmartSettings", "Explode Lines",
                    "Smart Explode Lines: components (null = every moved one), reference point, picked points (json)")
    setattr(obj, SMART_PROP, True)
    store(obj, names, ref, points)
    taken = {o.Label for o in asm.Document.Objects if o is not obj}
    n = 1
    while "%s%d" % (LABEL, n) in taken:
        n += 1
    obj.Label = "%s%d" % (LABEL, n)
    rebuild(obj)
    return obj


def store(obj, names, ref, points):
    obj.SmartSettings = json.dumps({"components": sorted(names) if names is not None else None,
                                    "ref": ref if ref in REFS else REFS[0], "points": points or {}})


def dissolve(obj):
    """Dissolve Smart Explode Lines: a plain explode line sketch with the lines as they are now."""
    setattr(obj, SMART_PROP, False)
    doc = obj.Document
    taken = {o.Label for o in doc.Objects if o is not obj}
    n = 1
    while "3DExplode%d" % n in taken:
        n += 1
    obj.Label = "3DExplode%d" % n
    return obj


# ----------------------------------------------------------------------------- PropertyManager
class SmartLinesPanel:
    def __init__(self, asm, view, obj=None):
        from PySide import QtCore, QtWidgets
        import FreeCADGui as Gui
        from . import asmpm
        self.asm, self.view, self.obj, self.doc = asm, view, obj, asm.Document
        s = _settings(obj) if obj is not None else {}
        self.points = dict(s.get("points") or {})
        box, lay = asmpm._box("Components to connect", "Smart Explode Lines", "ASSEMBLIES_EXPLODE_LINE_SKETCH")
        self.list = QtWidgets.QListWidget()
        self.list.setObjectName("FW_SmartLinesComponents")
        self.list.setStyleSheet(asmpm.PICK_STYLE)
        self.list.setFixedHeight(asmpm._rows(self.list, 6))
        names = s.get("components")
        for comp in moved(asm, view):
            it = QtWidgets.QListWidgetItem(comp.Label)
            it.setData(QtCore.Qt.UserRole, comp.Name)
            it.setFlags(it.flags() | QtCore.Qt.ItemIsUserCheckable)
            on = names is None or comp.Name in names
            it.setCheckState(QtCore.Qt.Checked if on else QtCore.Qt.Unchecked)
            self.list.addItem(it)
        lay.addWidget(self.list)
        obox, olay = asmpm._box("Options")
        olay.addWidget(QtWidgets.QLabel("Reference Point:"))
        self.radios = {}
        want = s.get("ref") or REFS[0]
        for r in REFS:
            b = QtWidgets.QRadioButton(r)
            b.setObjectName("FW_SmartLinesRef" + r.replace(" ", ""))
            b.setChecked(r == want)
            b.toggled.connect(lambda *_a: self._ref())
            olay.addWidget(b)
            self.radios[r] = b
        self.hint = QtWidgets.QLabel("Click a point on a component for its line.")
        self.hint.setObjectName("FW_SmartLinesHint")
        self.hint.setWordWrap(True)
        olay.addWidget(self.hint)
        self.form = [box, obox]
        self._ref()
        self.doc.openTransaction("Edit " + obj.Label if obj is not None else LABEL)
        Gui.Selection.addObserver(self, 0)

    def ref(self):
        return next((r for r, b in self.radios.items() if b.isChecked()), REFS[0])

    def _ref(self):
        self.hint.setVisible(self.ref() == "Select point")

    def chosen(self):
        from PySide import QtCore
        items = [self.list.item(i) for i in range(self.list.count())]
        on = [it.data(QtCore.Qt.UserRole) for it in items if it.checkState() == QtCore.Qt.Checked]
        return None if len(on) == len(items) else on      # None: every moved component (new ones too)

    def pick(self, comp, point):
        """Select point: point (in the assembly) on comp starts its line."""
        local = _ax().gplacement(comp).inverse().multVec(point)
        self.points[comp.Name] = list(local)

    def addSelection(self, doc, obj, sub, pnt):
        if self.ref() != "Select point" or not pnt:
            return
        try:
            names = {c.Name: c for c in moved(self.asm, self.view)}
            o = self.doc.getObject(obj)
            path = o.getSubObjectList(sub) if (o is not None and sub) else [o]
            comp = next((p for p in path if p is not None and p.Name in names), None)
            if comp is not None:
                self.pick(comp, App.Vector(*pnt))
        except Exception as _fw_err:
            _fw_log("asmsmartlines:pick", _fw_err)

    def removeSelection(self, *a):
        pass

    def clearSelection(self, *a):
        pass

    def setPreselection(self, *a):
        pass

    def _close(self):
        import FreeCADGui as Gui
        try:
            Gui.Selection.removeObserver(self)
        except Exception as _fw_err:
            _fw_log("asmsmartlines:close", _fw_err)

    def accept(self):
        import FreeCADGui as Gui
        self._close()
        names, ref = self.chosen(), self.ref()
        if self.obj is None:
            self.obj = make(self.asm, self.view, names, ref, self.points)
        else:
            store(self.obj, names, ref, self.points)
            rebuild(self.obj)
        self.doc.commitTransaction()
        Gui.Control.closeDialog()
        return True

    def reject(self):
        import FreeCADGui as Gui
        self._close()
        self.doc.abortTransaction()
        Gui.Control.closeDialog()
        return True

    def getStandardButtons(self):
        from PySide import QtWidgets
        return int(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)


def start(asm, view, obj=None):
    """Opens the PM (the view exploded first, as SolidWorks shows the lines on the exploded view)."""
    import FreeCADGui as Gui
    ax = _ax()
    if not ax.is_exploded(view):
        ax.explode(asm, view)
    if Gui.Control.activeDialog():
        Gui.Control.closeDialog()
    panel = SmartLinesPanel(asm, view, obj)
    Gui.Control.showDialog(panel)
    return panel


# ----------------------------------------------------------------------------- install
def install():
    """Wraps Smart Explode Lines (the view's right-click, Animation's and the ConfigurationManager's), the explode
    line sketch's edit and right-click, and Explode (the feature's lines made again)."""
    el, ax = _el(), _ax()
    if getattr(el, "_fw_smartpm", False):
        return
    smart0, edit0 = el.smart_lines, el.edit

    def smart_lines(asm, view, obj=None):
        if obj is None and enabled():
            from PySide import QtCore
            QtCore.QTimer.singleShot(0, lambda: start(asm, view))     # after the menu's transaction closes
            return None
        return smart0(asm, view, obj)

    def edit(obj):
        if is_smart(obj) and enabled():
            asm, view = el.assembly(obj), el.view_of(obj)
            if asm is not None and view is not None:
                return start(asm, view, obj)
        return edit0(obj)

    el.smart_lines, el.edit = smart_lines, edit
    explode0 = ax.explode

    def explode(asm, view):
        r = explode0(asm, view)
        for o in smart_objects(asm, view):
            try:
                rebuild(o)
            except Exception as _fw_err:
                _fw_log("asmsmartlines:rebuild", _fw_err)
        return r
    ax.explode = explode

    cls = el.ViewProviderExplodeLines
    menu0 = cls.setupContextMenu

    def setupContextMenu(self, vobj, menu):
        obj = vobj.Object
        if not (is_smart(obj) and enabled()):
            return menu0(self, vobj, menu)
        a = menu.addAction("Edit Feature")
        a.triggered.connect(lambda: el.edit(obj))
        b = menu.addAction("Dissolve Smart Explode Lines")
        b.triggered.connect(lambda: el._in_transaction(el.assembly(obj) or obj, "Dissolve Smart Explode Lines",
                                                       lambda: dissolve(obj)))
    cls.setupContextMenu = setupContextMenu
    el._fw_smartpm = True
