# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Variable Size Fillet PropertyManager.

SolidWorks: Fillet > Variable Size. Items To Fillet takes the edges; Variable Radius Parameters
lists the edge's vertices (V1, V2) and its control points (P1, P2 ...) between them. Click a row
(or several) and type its radius R; a control point also has its place P along the edge (%).
Every row of a newly picked edge is "Unassigned": a vertex needs a radius before the fillet is made,
a control point with none follows its neighbours. Set Unassigned gives
the R value to every unassigned row, Set All to every row. Number of instances is how many
control points there are. Smooth transition blends the radius between the rows, Straight
transition changes it in a straight line. Each row has a callout on the model with its R (and P),
which can be typed there too.

The feature is directfeatures.VARIABLE_FILLET; this page writes its StartRadius, EndRadius,
ControlPoints, PointRadii (0 = unassigned), PointPositions and Transition, and for an Asymmetric
fillet the second distances StartRadius2, EndRadius2 and PointRadii2. With several edges each has
its own rows (V3, V4 ... on the second); those that differ from the first edge's are in EdgeRadii.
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

import copy
import json

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtWidgets

from . import keepover, simplefeature as sf

HIDDEN = ("StartRadius", "EndRadius", "ControlPoints", "PointRadii", "PointPositions", "Transition",
          "StartRadius2", "EndRadius2", "PointRadii2", "OneFace", "BossesReachDown", "EdgeRadii", "SetbackDistances")
CALLOUTS = 24       # at most this many value boxes on the model
TRANSITIONS = ("Smooth transition", "Straight transition")


def _numbers(text):
    from .directfeatures import _numbers as numbers
    try:
        return numbers(text)
    except Exception:
        return []


def _fmt(value):
    return ("%.4f" % value).rstrip("0").rstrip(".")


def rows_of(obj):
    """[(name, radius or None, position % or None)]: V1, P1..Pn, V2."""
    count = int(getattr(obj, "ControlPoints", 0) or 0)
    radii = _numbers(getattr(obj, "PointRadii", ""))
    where = _numbers(getattr(obj, "PointPositions", ""))
    if len(where) != count:
        where = [100.0 * (k + 1.0) / (count + 1.0) for k in range(count)]
    out = [("V1", float(obj.StartRadius) or None, None)]
    for k in range(count):
        r = radii[k] if k < len(radii) and radii[k] > 0 else None
        out.append(("P%d" % (k + 1), r, where[k]))
    out.append(("V2", float(obj.EndRadius) or None, None))
    return out


def edge_keys(obj, blend=None):
    """The picked edges that have rows of their own: only the first under Continuous edge blend."""
    keys = []
    for source, subs in getattr(obj, "Edges", None) or []:
        keys += [(source.Name, s) for s in (subs if isinstance(subs, (list, tuple)) else [subs])]
    return keys[:1] if (obj.ContinuousBlend if blend is None else blend) else keys


def edge_rows_of(obj):
    """([(name, radius, position)], [distance 2]) of every picked edge, one edge after the other."""
    rows = rows_of(obj)
    second = second_of(obj, rows)
    count = max(1, len(edge_keys(obj)))
    from .directfeatures import edge_radii
    own = edge_radii(obj, count) if count > 1 else None
    if own is None:
        return _named(rows * count, len(rows)), second * count
    rows, second = [], []
    for start, radii, where, end, start2, radii2, end2 in own:
        rows += [("V", start or None, None)] + [("P", r or None, p) for r, p in zip(radii, where)] + [("V", end or None, None)]
        second += [start2 or start or None] + [r or None for r in radii2] + [end2 or end or None]
    return _named(rows, len(rows) // count), second


def _named(rows, size):
    """The rows named V1, P1, V2, then V3, P2, V4 on the next edge."""
    out = []
    for i, (_n, r, p) in enumerate(rows):
        k, j = divmod(i, size)
        out.append(("V%d" % (2 * k + (1 if j == 0 else 2)) if j in (0, size - 1) else "P%d" % (k * (size - 2) + j), r, p))
    return out


def second_of(obj, rows):
    """Distance 2 of each row (None: unassigned)."""
    between = _numbers(getattr(obj, "PointRadii2", ""))
    between = [between[k] if k < len(between) and between[k] > 0 else None for k in range(len(rows) - 2)]
    return [obj.StartRadius2.Value or rows[0][1]] + between + [obj.EndRadius2.Value or rows[-1][1]]


def write(obj, rows, second=None, size=None):
    """Store rows (as edge_rows_of gives them, size to an edge) on the feature, with their second distances."""
    size = size or len(rows)
    groups = [rows[i:i + size] for i in range(0, len(rows), size)]
    others = [(second or [])[i:i + size] or [None] * size for i in range(0, len(rows), size)]
    own = [[g[0][1] or 0, [r or 0 for _n, r, _p in g[1:-1]], [round(p, 4) for _n, _r, p in g[1:-1]], g[-1][1] or 0,
            o[0] or 0, [r or 0 for r in o[1:-1]], o[-1] or 0] for g, o in zip(groups, others)]
    obj.EdgeRadii = "" if all(g == own[0] for g in own) else json.dumps(own)
    rows, second = groups[0], second and second[:size]
    points = rows[1:-1]
    obj.StartRadius = rows[0][1] or 0
    obj.EndRadius = rows[-1][1] or 0
    obj.ControlPoints = len(points)
    obj.PointRadii = ", ".join(_fmt(r) if r else "0" for _n, r, _p in points)
    obj.PointPositions = ", ".join(_fmt(p) for _n, _r, p in points)
    if second is not None:
        obj.StartRadius2, obj.EndRadius2 = second[0] or 0, second[-1] or 0
        obj.PointRadii2 = ", ".join(_fmt(r) if r else "0" for r in second[1:-1])


def missing(obj):
    """What the page still needs before OK: a radius for each vertex, and the setback distances."""
    names = [n for n, r, _p in edge_rows_of(obj)[0] if n[0] == "V" and not r]
    if names:
        return "%s %s no radius. Type it in R, or use Set Unassigned or Set All." % (
            ", ".join(names), "has" if len(names) == 1 else "have")
    from .directfeatures import setbacks_missing
    return setbacks_missing(obj)


def set_instances(rows, count):
    """Number of instances: control points spread evenly again, radii kept where there were points."""
    old = rows[1:-1]
    points = []
    for k in range(count):
        r = old[k][1] if k < len(old) else None
        points.append(("P%d" % (k + 1), r, 100.0 * (k + 1.0) / (count + 1.0)))
    return [rows[0]] + points + [rows[-1]]


def _fw_retyped(spin):
    """True when the field's text is not what its value shows: a number typed and not taken yet.
    An untouched field is left alone (taking its rounded text again moved linked values: Flex's
    Radius 26.74 turned a typed Angle back to 89.99)."""
    try:
        return spin.text() != spin.prefix() + spin.textFromValue(spin.value()) + spin.suffix()
    except Exception:
        return True


class _StripHost:
    """What the selection toolbar (selectiontoolbar.Strip) works on: the part before the fillet, the
    picked edges' names on it, and a way to add a set of them to the box."""

    def __init__(self, panel):
        self.panel = panel
        self.items = []

    @property
    def base(self):
        return self.panel.obj.BaseFeature

    @property
    def body(self):
        return self.panel.obj.getParentGeoFeatureGroup()

    @property
    def overlay(self):
        return self.panel.overlay

    def update(self):
        self.panel.take_edges([n for n in self.items if n])
        self.items = []


class Panel(sf.Panel):
    def __init__(self, obj):
        super().__init__(obj)
        labels = {f.name: f.label for f in self.spec.fields}
        for name in HIDDEN:
            w = self.widgets.get(name)
            if w is None:
                continue
            for x in (w if isinstance(w, list) else [w]):
                x.setVisible(False)
                form = x.parentWidget().layout() if x.parentWidget() else None
                label = form.labelForField(x) if isinstance(form, QtWidgets.QFormLayout) else None
                if label is not None:
                    label.setVisible(False)
                elif x.parentWidget() is not None:
                    # a text field has its heading on a row of its own ("Control point radii" was left
                    # showing over nothing)
                    for heading in x.parentWidget().findChildren(QtWidgets.QLabel):
                        if heading.text() == labels.get(name):
                            heading.setVisible(False)
        # the base page writes every field's box when one changes: these hidden ones hold old values
        self.spec = copy.copy(self.spec)
        self.spec.fields = [f for f in self.spec.fields if f.name not in HIDDEN]
        self.rows, self.second = edge_rows_of(obj)
        self.keys = edge_keys(obj)
        self._known = {}
        self._two = None
        self.callouts = []
        self._items_extras()
        box = self.widgets["Method"].parentWidget()
        lay = box.layout()
        self._row = lay.getWidgetPosition(self.widgets["Method"])[0]

        def put(*row):          # under Symmetric / Asymmetric, above the other fields
            self._row += 1
            lay.insertRow(self._row, *row)
        self.points = QtWidgets.QListWidget(box)
        self.points.setObjectName("SWVarFilletPoints")
        self.points.setToolTip("Vertices and control points of the edge: click one (Ctrl for more) to set its radius")
        self.points.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        self.points.setMaximumHeight(110)
        self.points.itemSelectionChanged.connect(self._row_picked)
        put(self.points)
        self.radius = QtWidgets.QDoubleSpinBox(box)
        self.radius.setObjectName("SWVarFilletRadius")
        self.radius.setRange(0.001, 1e6)
        self.radius.setDecimals(3)
        self.radius.setSuffix(" mm")
        from . import filletpm
        last = filletpm.params().GetFloat("VariableFilletRadius", 2.0)
        self.radius.setValue(self.rows[0][1] or last)
        self.radius.setKeyboardTracking(False)      # taken when the typing ends (Enter, Tab, OK)
        self.radius.valueChanged.connect(self._radius_typed)
        self._same_again(self.radius, self._radius_typed)
        self.radius_label = QtWidgets.QLabel("R", box)
        put(self.radius_label, self.radius)
        self.radius2 = QtWidgets.QDoubleSpinBox(box)
        self.radius2.setObjectName("SWVarFilletRadius2")
        self.radius2.setRange(0.001, 1e6)
        self.radius2.setDecimals(3)
        self.radius2.setSuffix(" mm")
        self.radius2.setValue(self.second[0] or last)
        self.radius2.setKeyboardTracking(False)
        self.radius2.valueChanged.connect(self._radius2_typed)
        self._same_again(self.radius2, self._radius2_typed)
        self.radius2_label = QtWidgets.QLabel("D2", box)
        put(self.radius2_label, self.radius2)
        self.position = QtWidgets.QDoubleSpinBox(box)
        self.position.setObjectName("SWVarFilletPosition")
        self.position.setRange(0.1, 99.9)
        self.position.setDecimals(1)
        self.position.setSuffix(" %")
        self.position.setKeyboardTracking(False)      # taken when the typing ends (Enter, Tab, OK)
        self.position.valueChanged.connect(self._position_typed)
        put("P", self.position)
        buttons = QtWidgets.QHBoxLayout()
        self.set_unassigned = QtWidgets.QPushButton("Set Unassigned", box)
        self.set_unassigned.setObjectName("SWVarFilletSetUnassigned")
        self.set_unassigned.clicked.connect(lambda: self.set_rows_radius(False))
        self.set_all = QtWidgets.QPushButton("Set All", box)
        self.set_all.setObjectName("SWVarFilletSetAll")
        self.set_all.clicked.connect(lambda: self.set_rows_radius(True))
        buttons.addWidget(self.set_unassigned)
        buttons.addWidget(self.set_all)
        put(buttons)
        self.instances = QtWidgets.QSpinBox(box)
        self.instances.setObjectName("SWVarFilletInstances")
        self.instances.setRange(0, 25)
        self.instances.setValue(self._size() - 2)
        self.instances.setKeyboardTracking(False)      # taken when the typing ends (Enter, Tab, OK)
        self.instances.setToolTip("Number of instances: control points along each edge")
        self.instances.valueChanged.connect(self._instances_typed)
        lay.addRow("Number of instances", self.instances)
        self.transition = []
        group = QtWidgets.QButtonGroup(box)
        current = str(getattr(obj, "Transition", TRANSITIONS[0]))
        for text in TRANSITIONS:
            r = QtWidgets.QRadioButton(text, box)
            r.setObjectName("SWVarFillet" + text.split()[0])
            r.setChecked(text == current)
            group.addButton(r)
            r.toggled.connect(lambda on, t=text: on and self._transition(t))
            lay.addRow(r)
            self.transition.append(r)
        self._sizes_shown()
        self._fill()
        if self.points.count():
            self.points.item(0).setSelected(True)
        self._setback_box()

    # ---- Setback Parameters, as on the Constant Size page: a distance along each edge at each picked corner
    def _setback_box(self):
        from . import filletpm
        if self.active == "SetbackVertices":        # it takes clicks only when it is clicked itself
            self._activate("Edges")
        corners = self.lists["SetbackVertices"]
        box = corners.parentWidget()
        lay = box.layout()
        self.setback = QtWidgets.QDoubleSpinBox(box)
        self.setback.setObjectName("SWVarFilletSetbackDistance")
        self.setback.setToolTip("Distance")
        self.setback.setRange(0.001, 1e6)
        self.setback.setDecimals(3)
        self.setback.setSuffix(" mm")
        self.setback.setKeyboardTracking(False)
        self.setback.setValue(filletpm.params().GetFloat("FilletSetbackDistance", 4.0))
        self.setback.valueChanged.connect(self._setback_typed)
        lay.insertRow(0, "D", self.setback)
        self.distances = QtWidgets.QListWidget(box)
        self.distances.setObjectName("SWVarFilletSetbackDistances")
        self.distances.setToolTip("Setback Distances")
        self.distances.setMaximumHeight(70)
        self.distances.currentRowChanged.connect(self._distance_row)
        lay.addRow(self.distances)
        buttons = QtWidgets.QHBoxLayout()
        for text, every in (("Set Unassigned", False), ("Set All", True)):
            b = QtWidgets.QPushButton(text, box)
            b.setObjectName("SWVarFilletSetback" + text.replace(" ", ""))
            b.clicked.connect(lambda _on=False, every=every: self.set_distances(every))
            buttons.addWidget(b)
        lay.addRow(buttons)
        corners.currentRowChanged.connect(lambda _row: self._fill_distances())
        from .directfeatures import setback_table
        edges = self._names("Edges")
        self.setbacks = {v: {edges[k]: d for k, d in row.items() if k < len(edges)}
                         for v, (_shape, row) in zip(self._names("SetbackVertices"), setback_table(self.obj))}
        self._fill_distances()

    def _names(self, field):
        return [(source.Name, s) for source, subs in getattr(self.obj, field, None) or []
                for s in (subs if isinstance(subs, (list, tuple)) else [subs])]

    def _keep_setbacks(self):
        """Store the distances: a new corner's are unassigned, an edge taken out loses its own."""
        if getattr(self, "setbacks", None) is None:
            return
        from . import directfeatures
        names, rows = self._names("Edges"), []
        picked = [e for _src, e in directfeatures._picked_edges(self.obj)]
        for v, (_src, shape) in zip(self._names("SetbackVertices"), sf.elements(self.obj, "SetbackVertices")):
            have = self.setbacks.get(v, {})
            self.setbacks[v] = row = {n: have.get(n) for n, e in zip(names, picked)
                                      if any((x.Point - shape.Point).Length < 1e-6 for x in e.Vertexes)}
            rows.append({names.index(n): d for n, d in row.items()})
        text = json.dumps(rows) if rows else ""
        if self.obj.SetbackDistances != text:
            self.obj.SetbackDistances = text

    def _corner(self):
        """The distances of the highlighted corner (the last one picked when none is)."""
        corners = self._names("SetbackVertices")
        row = self.lists["SetbackVertices"].currentRow()
        return self.setbacks.get(corners[row if 0 <= row < len(corners) else -1], {}) if corners else {}

    def _fill_distances(self):
        keep = self.distances.currentRow()
        self.distances.blockSignals(True)
        self.distances.clear()
        for k, (name, d) in enumerate(self._corner().items()):
            self.distances.addItem("Edge<%d>: %s" % (k + 1, _fmt(d) + " mm" if d else ""))
            self.distances.item(k).setToolTip(name[1])
        if 0 <= keep < self.distances.count():
            self.distances.setCurrentRow(keep)
        self.distances.blockSignals(False)

    def _distance_row(self, row):
        have = list(self._corner().values())
        if 0 <= row < len(have) and have[row]:
            self.setback.blockSignals(True)
            self.setback.setValue(have[row])
            self.setback.blockSignals(False)

    def _setback_typed(self, value):
        from . import filletpm
        filletpm.params().SetFloat("FilletSetbackDistance", value)
        corner, row = self._corner(), self.distances.currentRow()
        if 0 <= row < len(corner):
            corner[list(corner)[row]] = value
            self._store()

    def set_distances(self, every):
        for row in (self.setbacks.get(v, {}) for v in self._names("SetbackVertices")):
            row.update({n: self.setback.value() for n, d in row.items() if every or not d})
        self._store()

    # ---- Items To Fillet as the Constant Size page has it (SolidWorks: the same box on every
    # Fillet Type): the edge box with no heading of its own, Show selection toolbar, Full / Partial
    # / No preview. The settings are the Constant Size page's (FilletSelectionToolbar, FilletPreview).
    def _items_extras(self):
        from . import filletpm
        self.preview_buttons = []
        self.toolbar_box = None
        self.host = _StripHost(self)
        keep = self.widgets["KeepFeatures"]
        options = keep.parentWidget()
        options.layout().insertRow(0, filletpm.DressUpPanel._through_box(self.host, options))
        self.overlay = None
        self.strip = None
        self._base_shown = False
        self._edge_subs = self._base_subs()
        edges = self.widgets.get("Edges")
        heading = getattr(self, "headings", {}).get("Edges")
        if heading is not None:
            heading.hide()          # the group's title (Items To Fillet) names the box
        form = edges.parentWidget().layout() if edges is not None and edges.parentWidget() else None
        if not isinstance(form, QtWidgets.QFormLayout):
            return
        row = form.getWidgetPosition(edges)[0] + 1
        self.toolbar_box = QtWidgets.QCheckBox("Show selection toolbar")
        self.toolbar_box.setObjectName("SWVarFilletSelectionToolbar")
        self.toolbar_box.setToolTip("After an edge is picked, show buttons next to it that add its loop, "
                                    "its feature's edges, or all convex or concave edges")
        self.toolbar_box.setChecked(filletpm.params().GetBool("FilletSelectionToolbar", True))
        self.toolbar_box.toggled.connect(self._toolbar_toggled)
        form.insertRow(row, self.toolbar_box)
        group = QtWidgets.QButtonGroup(self.toolbar_box)
        chosen = filletpm.params().GetString("FilletPreview", filletpm.PREVIEWS[0])
        for k, text in enumerate(filletpm.PREVIEWS):
            r = QtWidgets.QRadioButton(text)
            r.setObjectName("SWVarFillet%s" % text.replace(" ", ""))
            r.setChecked(text == chosen)
            group.addButton(r)
            form.insertRow(row + 2 + k, r)      # under Tangent propagation
            self.preview_buttons.append(r)
            r.toggled.connect(lambda on, t=text: on and self._preview_changed(t))
        try:
            self.overlay = filletpm.Overlay(self.obj)
            view = filletpm._view_widget()
            if view is not None:
                from . import selectiontoolbar
                self.strip = selectiontoolbar.Strip(self.host, view)
        except Exception as _fw_err:
            _fw_log("variablefilletpm.py:extras", _fw_err)

    def preview_mode(self):
        for b in getattr(self, "preview_buttons", None) or []:
            if b.isChecked():
                return b.text()
        return "Full preview"

    def _preview_changed(self, text):
        from . import filletpm
        filletpm.params().SetString("FilletPreview", text)
        self._preview()

    def _preview(self, on=None):
        """Full preview: the filleted part. No preview: the part as it was. Partial preview: the part
        as it was with the new faces of the first edge drawn over it (the Constant Size page's way)."""
        super()._preview(on)
        try:
            obj = self.obj
            base = getattr(obj, "BaseFeature", None)
            vobj = getattr(obj, "ViewObject", None)
            if vobj is None or base is None or getattr(base, "ViewObject", None) is None:
                return
            if on is not None:              # the page closes: the result shows as usual
                if self._base_shown:
                    base.ViewObject.Visibility = False
                    self._base_shown = False
                vobj.Visibility = bool(on)
                if self.overlay is not None:
                    self.overlay.show_preview([])
                return
            mode = self.preview_mode()
            full = mode == "Full preview" or "Invalid" in obj.State
            vobj.Visibility = full
            base.ViewObject.Visibility = not full
            self._base_shown = not full
            faces = []
            if mode == "Partial preview" and "Invalid" not in obj.State:
                from . import filletpm
                edge = self._edge()
                faces = filletpm.new_faces(base.Shape, obj.Shape)
                if edge is not None:
                    reach = max([r for _n, r, _p in self.rows if r] + [r for r in self.second if r] + [0.1]) * 1.5
                    faces = [f for f in faces if f.distToShape(edge)[0] < reach]
            if self.overlay is not None:
                self.overlay.show_preview(faces)
        except Exception as _fw_err:
            _fw_log("variablefilletpm.py:preview", _fw_err)

    def _base_subs(self):
        """The picked edges' names on the part before the fillet (the names the toolbar's sets use)."""
        base = getattr(self.obj, "BaseFeature", None)
        out = []
        for source, subs in getattr(self.obj, "Edges", None) or []:
            for s in (subs if isinstance(subs, (list, tuple)) else [subs]):
                if source is base and s and s not in out:
                    out.append(s)
        return out

    def _toolbar_toggled(self, on):
        from . import filletpm
        filletpm.params().SetBool("FilletSelectionToolbar", on)
        if self.strip is None:
            return
        subs = self._base_subs()
        if on and subs:
            self.strip.show_for(subs[-1])
        else:
            self.strip.close_strip()

    def _strip_after(self):
        """The selection toolbar next to a newly picked edge (SolidWorks), else away."""
        before = getattr(self, "_edge_subs", [])
        now = self._base_subs()
        self._edge_subs = now
        if self.strip is None or now == before:
            return
        added = [s for s in now if s not in before]
        if self.toolbar_box is not None and self.toolbar_box.isChecked() and len(added) == 1 \
                and added[0].startswith("Edge"):
            self.strip.show_for(added[0])
        else:
            self.strip.close_strip()

    def take_edges(self, names):
        """The selection toolbar's set: its edges go in the box (on the part before the fillet)."""
        base = getattr(self.obj, "BaseFeature", None)
        if base is None:
            return
        pairs = []
        for source, subs in getattr(self.obj, "Edges", None) or []:
            for s in (subs if isinstance(subs, (list, tuple)) else [subs]):
                pairs.append((source, s))
        for n in names:
            if (base, n) not in pairs:
                pairs.append((base, n))
        merged = []
        for source, s in pairs:
            for k, (src, subs) in enumerate(merged):
                if src is source:
                    merged[k] = (src, subs + [s])
                    break
            else:
                merged.append((source, [s]))
        self.obj.Edges = [(src, tuple(subs)) for src, subs in merged]
        self._edge_subs = self._base_subs()
        self._edges_changed()
        self._store()

    def addSelection(self, doc, name, sub, point):
        """Select through faces: a click on a face near an edge hidden behind it takes that edge."""
        from . import filletpm, refplane
        try:
            if self._alive() == doc and self.active == "Edges":
                base = self.host.base
                obj, leaf = refplane.resolve(App.getDocument(doc).getObject(name), sub or "")
                if base is not None and obj in (self.obj, base, self.host.body):
                    edge = filletpm.DressUpPanel._edge_through(self.host, base, leaf, point)
                    if edge is not None:
                        name, sub = base.Name, edge
        except Exception as _fw_err:
            _fw_log("variablefilletpm.py:through", _fw_err)
        super().addSelection(doc, name, sub, point)

    # ---- rows
    def _size(self):
        """How many rows an edge has."""
        return len(self.rows) // max(1, len(self.keys))

    def _changed(self, *args):
        if getattr(self, "keys", None) is not None and not self.busy and not getattr(self, "_fw_closed", False):
            self._edges_changed()
            self._keep_setbacks()
            keepover.touched(self)
        super()._changed(*args)

    def _edges_changed(self):
        """An edge that stays keeps its rows; a new one's are unassigned, at the first edge's places."""
        keys = edge_keys(self.obj, self.widgets["ContinuousBlend"].isChecked())
        if keys == self.keys:
            return
        n = self._size()
        for k, key in enumerate(self.keys or [None]):
            self._known[key] = self.rows[k * n:k * n + n], self.second[k * n:k * n + n]
        blank = [(name, None, p) for name, _r, p in self.rows[:n]], [None] * n
        rows, second, new = [], [], []
        for k, key in enumerate(keys or [None]):
            if key not in self._known:
                new += range(k * n, k * n + n)
            r, s = self._known.get(key, blank)
            r, s = set_instances(r, n - 2) if len(r) != n else r, s[:1] + (s[1:-1] + [None] * n)[:n - 2] + s[-1:]
            rows += r
            second += s
        self.rows, self.second, self.keys = _named(rows, n), second, keys
        for i in new:           # a corner it shares with an edge picked before has that edge's radius
            r = next((self.rows[j][1] for j in self._same_corner(i) if j not in new), None)
            if r:
                self.rows[i] = (self.rows[i][0], r, self.rows[i][2])
        self._listed = None
        write(self.obj, self.rows, self.second if self._asymmetric() else None, n)

    def _spots(self):
        """Where each row's vertex or control point is on its edge (None where there is no edge)."""
        from . import directfeatures
        edges = [e for _src, e in directfeatures._picked_edges(self.obj)]
        n = self._size()
        if len(edges) < len(self.keys) or not self.keys:
            return [None] * len(self.rows)
        try:            # V1 at the edge's far end (directfeatures.start_points)
            starts = directfeatures.start_points(self.obj)
        except Exception as _fw_err:
            _fw_log("variablefilletpm.py:v1", _fw_err)
            starts = []
        out = []
        for i, (_name, _r, p) in enumerate(self.rows):
            k, j = divmod(i, n)
            f = 0.0 if j == 0 else 1.0 if j == n - 1 else p / 100.0
            if directfeatures._starts_at_end(edges[k], starts[k] if k < len(starts) else None):
                f = 1.0 - f
            out.append(edges[k].valueAt(edges[k].getParameterByLength(f * edges[k].Length)))
        return out

    def _same_corner(self, row):
        """The rows of other edges at the same corner of the part (SolidWorks has one radius there)."""
        n = self._size()
        if len(self.keys) < 2 or self._asymmetric() or row % n not in (0, n - 1):
            return []
        spots = self._spots()
        return [j for j, at in enumerate(spots) if j // n != row // n and j % n in (0, n - 1)
                and at is not None and spots[row] is not None and (at - spots[row]).Length < 1e-6]

    def _fill(self):
        keep = [i.row() for i in self.points.selectedIndexes()]
        self.points.blockSignals(True)
        self.points.clear()
        # SolidWorks lists the vertices and control points of the picked edge: none before one is picked
        self._listed = self._edge() is not None
        two = self._asymmetric()

        def size(r):
            return (_fmt(r) + " mm") if r else "Unassigned"
        for (name, r, p), r2 in zip(self.rows if self._listed else [], self.second):
            text = "%s   D1 %s   D2 %s" % (name, size(r), size(r2)) if two else "%s   R %s" % (name, size(r))
            if p is not None:
                text += "   P %s%%" % _fmt(p)
            self.points.addItem(text)
        for i in range(self.points.count()):
            self.points.item(i).setHidden(any(j < i and self.rows[j][1] == self.rows[i][1] for j in self._same_corner(i)))
        for i in keep:
            if i < self.points.count():
                self.points.item(i).setSelected(True)
        self.points.blockSignals(False)
        self._callouts()

    def _asymmetric(self):
        return str(self.obj.Method) == "Asymmetric"

    def _sizes_shown(self):
        """R, or D1 and D2 (Asymmetric)."""
        two = self._asymmetric()
        if self._two == two:
            return
        if two:
            self.second = [r2 or r for (_n, r, _p), r2 in zip(self.rows, self.second)]
        first, self._two = self._two is None, two
        self.radius_label.setText("D1" if two else "R")
        self.radius2_label.setVisible(two)
        self.radius2.setVisible(two)
        if not first:
            self._row_picked()
            self._store()

    def _show(self):
        super()._show()
        try:
            if getattr(self, "toolbar_box", None) is not None:
                self._strip_after()
        except Exception as _fw_err:
            _fw_log("variablefilletpm.py:strip", _fw_err)
        try:
            if getattr(self, "transition", None):
                self._sizes_shown()
            if getattr(self, "points", None) is not None and getattr(self, "_listed", None) != (self._edge() is not None):
                self._fill()            # the first edge picked (or the last one taken out)
                if self._listed and self.points.count() and not self.points.selectedIndexes():
                    self.points.item(0).setSelected(True)
            if getattr(self, "setbacks", None) is not None:
                self._fill_distances()
        except Exception as _fw_err:
            _fw_log("variablefilletpm.py:show", _fw_err)

    def picked_rows(self):
        return sorted({i.row() for i in self.points.selectedIndexes()})

    def _row_picked(self):
        rows = self.picked_rows()
        if not rows:
            return
        name, r, p = self.rows[rows[-1]]
        for spin, size in ((self.radius, r), (self.radius2, self.second[rows[-1]])):
            if size:            # an unassigned row leaves the number there, to give it
                spin.blockSignals(True)
                spin.setValue(size)
                spin.blockSignals(False)
        self.position.blockSignals(True)
        self.position.setEnabled(p is not None)
        if p is not None:
            self.position.setValue(p)
        self.position.blockSignals(False)

    def _store(self):
        write(self.obj, self.rows, self.second if self._asymmetric() else None, self._size())
        self._keep_setbacks()
        self.obj.Document.recompute()
        self._preview()
        self._show()
        self._fill()

    def set_radius(self, rows, value):
        for i in sorted({j for i in rows for j in [i] + self._same_corner(i)}):
            name, _r, p = self.rows[i]
            self.rows[i] = (name, max(float(value), 0.001), p)
            if not self._asymmetric():
                self.second[i] = None           # Asymmetric starts from the radius
            elif p is None:
                self.second[i] = self.second[i] or self.rows[i][1]
        self._store()

    def _same_again(self, spin, take):
        """Typing the number a field shows already is no change to Qt: a picked row that has another one, or none,
        gets it all the same."""
        typed = []
        spin.lineEdit().textEdited.connect(typed.append)

        def done():
            if typed:
                del typed[:]
                take(spin.value())
        spin.editingFinished.connect(done)

    def _radius_typed(self, value):
        rows = self.picked_rows()
        if any(self.rows[i][1] != value for i in rows):
            self.set_radius(rows, value)

    def set_second(self, rows, value):
        for i in rows:
            self.second[i] = float(value)
        self._store()

    def _radius2_typed(self, value):
        rows = self.picked_rows()
        if any(self.second[i] != value for i in rows):
            self.set_second(rows, value)

    def set_position(self, row, value):
        name, r, p = self.rows[row]
        if p is None:
            return
        self.rows[row] = (name, r, min(max(float(value), 0.1), 99.9))
        self._store()

    def _position_typed(self, value):
        rows = [i for i in self.picked_rows() if self.rows[i][2] is not None]
        if rows:
            self.set_position(rows[-1], value)

    def set_rows_radius(self, every):
        """Set Unassigned / Set All: the R value goes to the unassigned rows, or to all of them."""
        value, value2 = self.radius.value(), self.radius2.value()
        if self._asymmetric():
            self.second = [value2 if every or not r2 else r2 for r2 in self.second]
        else:
            self.second = [None if every or not r else r2 for (_n, r, _p), r2 in zip(self.rows, self.second)]
        self.rows = [(n, value if (every or not r) else r, p) for n, r, p in self.rows]
        self._store()

    def _instances_typed(self, count):
        n, rows, second = self._size(), [], []
        for i in range(0, len(self.rows), n):
            r, s = self.rows[i:i + n], self.second[i:i + n]
            rows += set_instances(r, count)
            second += s[:1] + (s[1:-1] + [None] * count)[:count] + s[-1:]
        self.rows, self.second = _named(rows, count + 2), second
        self._store()

    def _transition(self, text):
        self.obj.Transition = text
        self.obj.Document.recompute()
        self._preview()
        self._show()

    # ---- callouts on the model, one per row
    def _edge(self):
        try:
            picked = sf.elements(self.obj, "Edges")
            base = self.obj.BaseFeature.Shape
            for _src, shape in picked:
                for e in ([shape] if shape.ShapeType == "Edge" else shape.Edges):
                    return e
        except Exception as _fw_err:
            _fw_log("variablefilletpm.py:249", _fw_err)
        return None

    def _callouts(self):
        from . import filletpm
        edge = self._edge()
        view = filletpm._view_widget()
        # All rows share the first callout's timer and viewport.
        if any(not filletpm.alive(c) or (view is not None and c.parentWidget() is not view)
               for c in self.callouts):
            self._clear_callouts()
        if edge is None or view is None:
            for c in self.callouts:
                # Forget the previous edge before hiding. The placement
                # timer would otherwise show its editable rows again.
                c.set_rows([], None)
            return
        spots, n = self._spots(), self._size()
        shown = [i for i in range(len(self.rows)) if spots[i] is not None and not self.points.item(i).isHidden()]
        if len(shown) > CALLOUTS:           # many edges: those of the picked rows' edges
            mine = {i // n for i in self.picked_rows()} or {0}
            shown = [i for i in shown if i // n in mine][:CALLOUTS]
        while len(self.callouts) < len(shown):
            callout = filletpm.Callout(self, view, self.callouts)
            self.callouts.append(callout)
        for c in self.callouts[len(shown):]:
            c.set_rows([], None)
        for i, c in zip(shown, self.callouts):
            name, r, p = self.rows[i]
            point = spots[i]
            rows = [(name + (" D1" if self._two else " R"), r, "mm", lambda v, i=i: self.set_radius([i], v))]
            if self._two:
                rows.append(("D2", self.second[i], "mm", lambda v, i=i: self.set_second([i], v)))
            if p is not None:
                rows.append(("P", p, "%", lambda v, i=i: self.set_position(i, v)))
            c.set_rows(rows, point)

    def set_size(self, value):          # Callout.set() of a one-row callout
        rows = self.picked_rows() or [0]
        self.set_radius(rows, value)

    def accept(self):
        for spin in (self.radius, self.radius2, self.position, self.instances, self.setback):
            try:
                if _fw_retyped(spin):
                    spin.interpretText()    # a number still being typed when OK is clicked counts
            except Exception as _fw_err:
                _fw_log("variablefilletpm.py:accept", _fw_err)
        from . import filletpm
        if not filletpm.Callout.take_pending(self.callouts):
            return False
        radius = self.radius.value()
        done = super().accept()
        if done is not False:
            filletpm.params().SetFloat("VariableFilletRadius", radius)
        return done

    def _close(self):
        for extra in (getattr(self, "strip", None), getattr(self, "overlay", None)):
            try:
                if extra is not None:
                    extra.remove()
            except Exception as _fw_err:
                _fw_log("variablefilletpm.py:close-extras", _fw_err)
        self.strip = None
        self.overlay = None
        self._clear_callouts()
        super()._close()

    def _clear_callouts(self):
        from . import filletpm
        for c in self.callouts:
            if not filletpm.alive(c):
                continue
            # Do not let focus loss rewrite the feature after commit or abort.
            for _, edit in c.rows:
                edit.blockSignals(True)
            c.anchor = None
            c.timer.stop()
            c.hide()
            c.deleteLater()
        self.callouts = []
