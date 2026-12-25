# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' DraftXpert tab of the Draft PropertyManager (neutral plane drafts).

- Add: Draft Angle, Neutral Plane and Faces to Draft as on Manual, then Apply: the draft is made
  at once and the page stays open for the next faces (each Apply is its own Draft feature and
  Undo step; the angle and neutral plane stay).
- Change: pick drafted faces (Draft items), then a new angle, neutral plane or Reverse direction and
  Change, or Remove. Only the picked faces change: FreeCAD's Draft is one feature for all its faces,
  so they leave it for a Draft of their own right after it (a Draft whose every face is picked is
  changed as it is). Existing Drafts lists the part's drafts by angle, neutral plane or direction of
  pull; a click on a row takes all their faces. Switch DraftXpertPerFace (off: whole Draft features).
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
from PySide import QtCore, QtWidgets

from . import filletpm

DRAFT = "PartDesign::Draft"


def boxes(panel):
    """The DraftXpert boxes (hidden while Manual is the tab)."""
    bar_box = filletpm._box("DraftXpert")
    bar = QtWidgets.QTabBar(bar_box)
    bar.setObjectName("SWDraftXpertTabs")
    for t in ("Add", "Change"):
        bar.addTab(t)
    bar.setExpanding(False)
    bar.blockSignals(True)
    bar.setCurrentIndex(1 if filletpm.params().GetInt("DraftXpertTab", 0) == 1 else 0)
    bar.blockSignals(False)
    bar_box.layout().addWidget(bar)
    panel.dx_bar = bar

    # Add: SolidWorks' Items to Draft (Draft angle, Neutral plane, Faces to draft, Apply). The
    # Manual page's own fields move in here while Add is the tab, so picks and values are shared
    items = filletpm._box("Items to Draft")
    panel.dx_rows = []
    for name in ("angle", "plane", "faces"):
        row = QtWidgets.QWidget(items)
        row.setObjectName("SWDraftXpertRow_" + name)
        lay = QtWidgets.QHBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        items.layout().addWidget(row)
        panel.dx_rows.append(row)
    apply = QtWidgets.QPushButton("Apply", items)
    apply.setObjectName("SWDraftXpertApply")
    apply.clicked.connect(lambda: apply_add(panel))
    items.layout().addWidget(apply)
    panel.dx_apply = apply
    panel.dx_items = items
    panel.dx_homes = None

    # Draft Analysis: Auto paint and the colour scale
    analysis = filletpm._box("Draft Analysis")
    panel.dx_paint = QtWidgets.QCheckBox("Auto paint", analysis)
    panel.dx_paint.setObjectName("SWDraftXpertAutoPaint")
    panel.dx_paint.setChecked(filletpm.params().GetBool("DraftXpertAutoPaint", False))
    panel.dx_paint.toggled.connect(lambda on: (filletpm.params().SetBool("DraftXpertAutoPaint", on), paint(panel)))
    analysis.layout().addWidget(panel.dx_paint)
    panel.dx_scale = Scale(panel, analysis)
    analysis.layout().addWidget(panel.dx_scale)
    panel.angle.valueChanged.connect(lambda v: panel.dx_scale.update())
    panel.dx_analysis = analysis

    change = filletpm._box("Drafts to Change")
    change.layout().addWidget(QtWidgets.QLabel("Draft items:", change))
    panel.dx_change_list = filletpm._ItemsList(panel, "SWDraftXpertChange")
    panel.dx_change_list.panel = _ChangeProxy(panel)
    panel.dx_change_list.installEventFilter(_Box(panel, "faces", panel.dx_change_list))
    change.layout().addWidget(panel.dx_change_list)
    change.layout().addWidget(QtWidgets.QLabel("Neutral plane:", change))
    row = QtWidgets.QHBoxLayout()
    panel.dx_reverse = QtWidgets.QToolButton(change)
    panel.dx_reverse.setObjectName("SWDraftXpertChangeReverse")
    panel.dx_reverse.setCheckable(True)
    panel.dx_reverse.setToolTip("Reverse Direction")
    try:
        from . import pmvalues
        panel.dx_reverse.setIcon(pmvalues.reverse_icon())
        panel.dx_reverse.setToolButtonStyle(QtCore.Qt.ToolButtonIconOnly)
    except Exception as _fw_err:
        _fw_log("draftxpert.py:reverse icon", _fw_err)
    panel.dx_reverse.toggled.connect(lambda on: setattr(panel, "dx_new_reverse", on))
    row.addWidget(panel.dx_reverse)
    panel.dx_plane_list = QtWidgets.QListWidget(change)
    panel.dx_plane_list.setObjectName("SWDraftXpertChangePlane")
    panel.dx_plane_list.setFixedHeight(26)
    panel.dx_plane_list.installEventFilter(_Box(panel, "plane", panel.dx_plane_list))
    row.addWidget(panel.dx_plane_list)
    change.layout().addLayout(row)
    row = QtWidgets.QHBoxLayout()
    row.addWidget(QtWidgets.QLabel("Draft angle", change))
    panel.dx_angle = filletpm._spin(change, "SWDraftXpertChangeAngle", "°", 0.01, 89.99)
    panel.dx_angle.setValue(panel.angle.value())
    row.addWidget(panel.dx_angle)
    change.layout().addLayout(row)
    buttons = QtWidgets.QHBoxLayout()
    for text, name, fn in (("Change", "SWDraftXpertChangeButton", change_drafts),
                           ("Remove", "SWDraftXpertRemove", remove_drafts)):
        b = QtWidgets.QPushButton(text, change)
        b.setObjectName(name)
        b.clicked.connect(lambda checked=False, fn=fn: fn(panel))
        buttons.addWidget(b)
    change.layout().addLayout(buttons)
    existing = filletpm._box("Existing Drafts")
    existing.layout().addWidget(QtWidgets.QLabel("Sort list by:", existing))
    panel.dx_sort = QtWidgets.QComboBox(existing)
    panel.dx_sort.setObjectName("SWDraftXpertSort")
    panel.dx_sort.addItems(list(SORTS))
    panel.dx_sort.activated.connect(lambda i: fill_existing(panel))
    existing.layout().addWidget(panel.dx_sort)
    panel.dx_existing = QtWidgets.QListWidget(existing)
    panel.dx_existing.setObjectName("SWDraftXpertExisting")
    panel.dx_existing.setFixedHeight(84)
    panel.dx_existing.itemClicked.connect(lambda item: _pick_existing(panel, item))
    existing.layout().addWidget(panel.dx_existing)
    panel.dx_active = "faces"
    panel.dx_new_plane = panel.dx_new_reverse = None    # changed on the page: None leaves each draft's own
    panel.dx_changing = []
    panel.dx_bar_box = bar_box
    panel.dx_change_boxes = [change, existing]
    bar.currentChanged.connect(lambda i: show(panel))
    return [bar_box, items, analysis, change, existing]


SORTS = ("Angle", "Neutral plane", "Direction of pull")


class _Box(QtCore.QObject):
    """A click in one of Change's boxes makes it the one taking picks."""

    def __init__(self, panel, key, widget):
        super().__init__(widget)
        self.panel, self.key = panel, key

    def eventFilter(self, watched, event):
        if not isinstance(event, QtCore.QEvent):
            return False
        if event.type() in (QtCore.QEvent.FocusIn, QtCore.QEvent.MouseButtonPress) and self.panel.dx_active != self.key:
            self.panel.dx_active = self.key
            _colour_boxes(self.panel)
        return False


def _colour_boxes(panel):
    for key, box in (("faces", panel.dx_change_list), ("plane", panel.dx_plane_list)):
        box.setStyleSheet("QListWidget { background: %s; }" % (filletpm.PICK_BLUE if panel.dx_active == key else "white"))


POSITIVE, REQUIRES, NEGATIVE = (0.2, 0.75, 0.25), (1.0, 0.85, 0.1), (0.9, 0.2, 0.2)


def _qcolor(rgb):
    from PySide import QtGui
    return QtGui.QColor.fromRgbF(*rgb)


class Scale(QtWidgets.QWidget):
    """SolidWorks' Draft Analysis colour scale: positive draft at the angle and over, faces that
    need draft between, negative draft at minus the angle and under."""

    def __init__(self, panel, parent):
        super().__init__(parent)
        self.panel = panel
        self.setObjectName("SWDraftXpertScale")
        self.setMinimumHeight(96)

    def rows(self):
        a = filletpm._number(self.panel.angle.value())
        return [(POSITIVE, "%s°" % a, "Positive draft"), (REQUIRES, "", "Requires draft"),
                (NEGATIVE, "-%s°" % a, "Negative draft")]

    def paintEvent(self, event):
        from PySide import QtGui
        p = QtGui.QPainter(self)
        h = self.height() - 8
        bar = QtCore.QRect(4, 4, 16, h)
        grad = QtGui.QLinearGradient(0, bar.top(), 0, bar.bottom())
        grad.setColorAt(0.0, _qcolor(POSITIVE))
        grad.setColorAt(0.33, _qcolor(POSITIVE))
        grad.setColorAt(0.34, _qcolor(REQUIRES))
        grad.setColorAt(0.66, _qcolor(REQUIRES))
        grad.setColorAt(0.67, _qcolor(NEGATIVE))
        grad.setColorAt(1.0, _qcolor(NEGATIVE))
        p.fillRect(bar, grad)
        p.setPen(self.palette().color(QtGui.QPalette.WindowText))
        p.drawRect(bar)
        for i, (_, value, text) in enumerate(self.rows()):
            y = bar.top() + int(h * (i + 0.5) / 3.0)
            if value:
                edge = bar.top() + int(h * (1 if i == 0 else 2) / 3.0)
                p.drawLine(bar.right(), edge, bar.right() + 5, edge)
                p.drawText(bar.right() + 8, edge + 4, value)
            p.drawText(bar.right() + 52, y + 4, text)
        p.end()


def _pull(panel):
    """The direction of pull: the neutral plane's normal (Reverse turns it)."""
    shape = panel._plane_shape()
    if shape is None:
        return None
    try:
        from . import partingdraft
        if partingdraft.true_pull_on():
            n = partingdraft.neutral_pull(*panel.plane) * (-1 if partingdraft.turned(*panel.plane) else 1)
        elif panel.plane[1].startswith("Face"):
            u0, u1, v0, v1 = shape.ParameterRange
            n = shape.normalAt((u0 + u1) / 2.0, (v0 + v1) / 2.0)
        else:
            n = panel.plane[0].Placement.Rotation.multVec(App.Vector(0, 0, 1))
    except Exception:
        return None
    if panel.reverse.isChecked():
        n = n.negative()
    return n


def face_draft(face, pull, samples=3):
    """(lowest, highest) draft angle in degrees over the face, against the pull direction."""
    import math
    u0, u1, v0, v1 = face.ParameterRange
    angles = []
    for i in range(samples):
        for j in range(samples):
            u = u0 + (u1 - u0) * (i + 0.5) / samples
            v = v0 + (v1 - v0) * (j + 0.5) / samples
            try:
                if not face.isPartOfDomain(u, v):
                    continue
                n = face.normalAt(u, v)
            except Exception:
                continue
            c = max(-1.0, min(1.0, n.dot(pull) / max(n.Length * pull.Length, 1e-12)))
            angles.append(math.degrees(math.asin(c)))
    if not angles:
        return None
    return min(angles), max(angles)


def colour_of(lowest, highest, angle):
    tol = 1e-4
    if lowest >= angle - tol:
        return POSITIVE
    if highest <= -angle + tol:
        return NEGATIVE
    return REQUIRES


def paint(panel):
    """Auto paint: every face of the part in its Draft Analysis colour, live, while Add is the tab."""
    overlay = getattr(panel, "overlay", None)
    if overlay is None:
        return
    painted = []
    if mode(panel) == "add" and panel.dx_paint.isChecked():
        pull = _pull(panel)
        f = panel.feature
        shape = f.Shape if (f is not None and panel.ok and not f.Shape.isNull()) else \
            (panel.base.Shape if panel.base is not None else None)
        if pull is not None and shape is not None:
            angle = panel.angle.value()
            for face in shape.Faces:
                span = face_draft(face, pull)
                if span is not None:
                    painted.append((face, colour_of(span[0], span[1], angle)))
    overlay.show_paint(painted)


def _find(layout, widget):
    """(layout, index) of the widget in the layout or one of its sub-layouts."""
    for i in range(layout.count()):
        item = layout.itemAt(i)
        if item.widget() is widget:
            return layout, i
        if item.layout() is not None:
            hit = _find(item.layout(), widget)
            if hit is not None:
                return hit
    return None


def _regroup(panel, add):
    """Add: the angle, neutral plane and faces fields move into Items to Draft; back otherwise."""
    moving = [(panel.angle, 0), (panel.reverse, 1), (panel.plane_list, 1), (panel.list, 2)]
    if add and panel.dx_homes is None:
        homes = []
        for w, _ in moving:
            parent = w.parentWidget()
            hit = _find(parent.layout(), w) if parent is not None and parent.layout() is not None else None
            if hit is None:
                return
            homes.append((w,) + hit)
        panel.dx_homes = homes
        for w, row in moving:
            panel.dx_rows[row].layout().addWidget(w)
    elif not add and panel.dx_homes is not None:
        for w, lay, index in sorted(panel.dx_homes, key=lambda h: h[2]):
            lay.insertWidget(index, w)
        panel.dx_homes = None


class _ChangeProxy:
    def __init__(self, panel):
        self.panel = panel

    @property
    def items(self):
        return self.panel.dx_changing

    def clear_items(self):
        self.panel.dx_changing = []
        _fill_change(self.panel)

    def remove_item(self, row):
        if 0 <= row < len(self.panel.dx_changing):
            del self.panel.dx_changing[row]
            _fill_change(self.panel)


def on(panel):
    return getattr(panel, "draft_tabs", None) is not None and panel.draft_tabs.currentIndex() == 1


def mode(panel):
    if not on(panel):
        return "manual"
    return "add" if panel.dx_bar.currentIndex() == 0 else "change"


def show(panel):
    """The boxes for the tab: Manual (all its own), DraftXpert Add (angle, neutral plane, faces,
    Apply) or Change (drafts to change, existing drafts)."""
    m = mode(panel)
    params = filletpm.params()
    params.SetInt("DraftTab", 0 if m == "manual" else 1)       # SolidWorks reopens on this tab
    if m != "manual":
        params.SetInt("DraftXpertTab", 0 if m == "add" else 1)
    for r in panel.type_radios:
        r.setVisible(m == "manual")
    if getattr(panel, "kind_box", None) is not None:
        # the tabs are no longer in Type of Draft: on DraftXpert the box would be an empty title
        filletpm.box_visible(panel.kind_box, m == "manual")
    if getattr(panel, "reduced", None) is not None and m != "manual":
        panel.reduced.setVisible(False)
    filletpm.box_visible(panel.dx_bar_box, m != "manual")
    for w in panel.dx_change_boxes:
        filletpm.box_visible(w, m == "change")
    if m != "manual" and panel.parting():
        panel.type_radios[0].setChecked(True)      # DraftXpert makes neutral plane drafts
    _regroup(panel, m == "add")
    filletpm.box_visible(panel.dx_items, m == "add")
    filletpm.box_visible(panel.dx_analysis, m == "add")
    manual_neutral = m == "manual" and not panel.parting()
    filletpm.box_visible(panel.angle_box, m == "manual")
    for w in panel.neutral_boxes:
        filletpm.box_visible(w, manual_neutral)
    for w in panel.parting_boxes:
        filletpm.box_visible(w, m == "manual" and panel.parting())
    if m == "change":
        panel.dx_active = "faces"
        panel.items = []
        panel.update()
        _show_tip(panel)
        fill_existing(panel)
        _fill_change(panel)
    else:
        panel._show_base()
        panel.update()


def _show_tip(panel):
    try:
        tip = panel.body.Tip
        for f in filletpm._features(panel.body):
            f.ViewObject.Visibility = f is tip
    except Exception as _fw_err:
        _fw_log("draftxpert.py:329", _fw_err)


def _drafts(panel):
    return [f for f in filletpm._features(panel.body) if f.TypeId == DRAFT and f is not panel.feature]


def _same_surface(a, b):
    """True when two faces lie on the same plane (others: same area and centre)."""
    try:
        if a.Surface.__class__.__name__ == "Plane" and b.Surface.__class__.__name__ == "Plane":
            na, nb = a.normalAt(0, 0), b.normalAt(0, 0)
            return na.getAngle(nb) < 1e-6 and abs((a.Vertexes[0].Point - b.Vertexes[0].Point).dot(na)) < 1e-6
        return abs(a.Area - b.Area) < 1e-6 and (a.CenterOfMass - b.CenterOfMass).Length < 1e-6
    except Exception:
        return False


def turned_faces(f):
    """The faces a draft turned: on a surface its base did not have (a face it only trimmed,
    next to a turned one, stays on its old plane and is not one). Or it now lies in one plane with a wall
    that leaned that way already: then it is a turned one when it stands over a face the draft was given."""
    base = f.BaseFeature.Shape if f.BaseFeature is not None else None
    if base is None:
        return []
    kept = {}
    for b in base.Faces:
        kept.setdefault(b.hashCode(), []).append(b)
    out = []
    for g in f.Shape.Faces:
        if any(g.isSame(b) for b in kept.get(g.hashCode(), ())):
            continue
        level = [b for b in base.Faces if _same_surface(g, b)]
        if level:
            try:
                given = [f.Base[0].Shape.getElement(s) for s in _subs(f)]
                if not given or min(_beside(b, g) for b in given) > min(_beside(b, g) for b in level) - 1e-6:
                    continue
            except Exception:
                continue
        out.append(g)
    return out


def per_face_on():
    try:
        return App.ParamGet(filletpm.PARAMS_FW).GetBool("DraftXpertPerFace", True)
    except Exception:
        return True


def _subs(f):
    """The names of the faces a Draft was given (faces of its base)."""
    return [s for s in f.Base[1] if s] if f.Base else []


def _apart(b, g):
    """(turn in radians, distance) from face b to the drafted face g, at a point inside g."""
    p = filletpm._point_inside(g) or g.CenterOfMass
    u, v = b.Surface.parameter(p)
    return (b.normalAt(u, v).getAngle(g.normalAt(*g.Surface.parameter(p))), (App.Vector(b.Surface.value(u, v)) - p).Length)


def _reach(b, g):
    """How far a point inside the face g is from the face b itself (not from its endless plane)."""
    import Part
    return b.distToShape(Part.Vertex(filletpm._point_inside(g) or g.CenterOfMass))[0]


def _beside(b, g):
    """How far a point inside the face g, moved onto b's surface, is from the face b: 0 when g stands over b."""
    import Part
    p = filletpm._point_inside(g) or g.CenterOfMass
    return b.distToShape(Part.Vertex(b.Surface.value(*b.Surface.parameter(p))))[0]


def given_face(f, g):
    """The name in the Draft's own list of the face it turned into g."""
    import math
    source, best = f.Base[0].Shape, None
    for sub in _subs(f):
        try:
            turn, gap = _apart(source.getElement(sub), g)
        except Exception:
            continue
        key = (abs(turn - math.radians(f.Angle.Value)) > 1e-3, _reach(source.getElement(sub), g))
        if best is None or key < best[0]:
            best = (key, sub)
    return best[1] if best is not None else None


def turned_from(f, subs):
    """The faces of the draft that came from its given faces subs."""
    return [g for g in turned_faces(f) if given_face(f, g) in subs]


def draft_of_face(panel, obj, sub):
    """(Draft feature, name in its own list) of the picked drafted face, else None."""
    try:
        face = obj.Shape.getElement(sub)
    except Exception:
        return None
    best = None         # two walls in one line with the same angle can be in two Drafts: the nearer one was picked
    for f in reversed(_drafts(panel)):
        try:
            for g in turned_faces(f):
                if _same_surface(face, g):
                    away = _reach(g, face)
                    if best is None or away < best[0] - 1e-6:
                        name = given_face(f, g)
                        if name is not None:
                            best = away, (f, name)
        except Exception as _fw_err:
            _fw_log("draftxpert.py:draft_of_face", _fw_err)
    return best[1] if best is not None else None


def _say(panel, text, bad=False):
    panel.message.setText(text)
    panel.message.setStyleSheet("color: #c00000;" if bad else "")
    panel.message.setVisible(bool(text))


def picked(panel, obj, sub):
    """A pick while Change is the tab: a drafted face goes in or out of Draft items; with the Neutral
    plane box active, a plane or flat face becomes the new neutral plane."""
    if mode(panel) != "change":
        return False
    from . import refplane
    obj, sub = refplane.resolve(obj, sub or "")
    if panel.dx_active == "plane":
        if refplane.kind_of(obj, sub) == "plane":
            panel.dx_new_plane = (obj, sub)
            panel.dx_active = "faces"
            _fill_change(panel)
            _say(panel, "")
        else:
            _say(panel, "Pick a plane or a flat face for the neutral plane.", True)
        return True
    found = []
    if obj.TypeId == DRAFT and not sub:
        found = [(obj, s) for s in _subs(obj)]
    elif sub.startswith("Face"):
        hit = draft_of_face(panel, obj, sub)
        if hit is None:
            _say(panel, "That face has no neutral plane draft. Pick a drafted face.", True)
            return True
        found = [hit] if per_face_on() else [(hit[0], s) for s in _subs(hit[0])]
    if found:
        _take(panel, found, toggle=True)
    return True


def _take(panel, found, toggle=False):
    if toggle and all(x in panel.dx_changing for x in found):
        panel.dx_changing = [x for x in panel.dx_changing if x not in found]
    else:
        panel.dx_changing += [x for x in found if x not in panel.dx_changing]
        first = found[0][0]
        panel.dx_angle.setValue(first.Angle.Value)
    if panel.dx_new_reverse is None and panel.dx_changing:
        blocked = panel.dx_reverse.blockSignals(True)
        panel.dx_reverse.setChecked(reversed_on_page(panel.dx_changing[0][0]))
        panel.dx_reverse.blockSignals(blocked)
    _say(panel, "")
    _fill_change(panel)


def plane_text(link):
    """A neutral plane as the page writes it: Face1@Pad, or the plane's own name."""
    try:
        obj, subs = link
        sub = (subs[0] if subs else "") if not isinstance(subs, str) else subs
        return "%s@%s" % (sub, obj.Label) if sub else obj.Label
    except Exception:
        return ""


def _fill_change(panel):
    panel.dx_change_list.clear()
    for i, (f, sub) in enumerate(panel.dx_changing, 1):
        panel.dx_change_list.addItem("Face<%d>  (%s, %s°)" % (i, f.Label, filletpm._number(f.Angle.Value)))
    panel.dx_plane_list.clear()
    if panel.dx_new_plane is not None:
        panel.dx_plane_list.addItem(plane_text(panel.dx_new_plane))
    elif panel.dx_changing:
        now = {plane_text(f.NeutralPlane) for f, _ in panel.dx_changing if f.NeutralPlane}
        if len(now) == 1:                           # several planes: the box stays empty, each keeps its own
            panel.dx_plane_list.addItem(now.pop())
    _colour_boxes(panel)
    edges = []
    for f, subs in _grouped(panel):
        try:
            edges += [e for face in turned_from(f, subs) for e in face.Edges]
        except Exception as _fw_err:
            _fw_log("draftxpert.py:401", _fw_err)
    panel.overlay.show_picks(edges)
    panel.overlay.show_preview([])


def _grouped(panel):
    out = []
    for f, sub in panel.dx_changing:
        row = next((r for r in out if r[0] is f), None)
        if row is None:
            out.append((f, [sub]))
        else:
            row[1].append(sub)
    return out


def _plane_of(f):
    """(the way it narrows before Reverse, height along that) of a draft's neutral plane."""
    from . import partingdraft
    obj, subs = f.NeutralPlane
    sub = subs[0] if subs else ""
    n = partingdraft.neutral_pull(obj, sub)
    return n, partingdraft.pull_of(obj, sub)[0].dot(n)


def reversed_on_page(f, neutral=None, on=None):
    """Reverse Direction as the page shows it for the Draft f; with on: the Reversed value that stands for it."""
    from . import partingdraft
    obj, subs = f.NeutralPlane if neutral is None else neutral
    sub = (subs if isinstance(subs, str) else subs[0]) if subs else ""
    return (bool(f.Reversed) if on is None else bool(on)) != partingdraft.turned(obj, sub)


def _direction_text(n):
    for axis, name in ((App.Vector(1, 0, 0), "X"), (App.Vector(0, 1, 0), "Y"), (App.Vector(0, 0, 1), "Z")):
        if abs(abs(n.dot(axis)) - 1.0) < 1e-6:
            return ("+" if n.dot(axis) > 0 else "-") + name
    return "(%.3g, %.3g, %.3g)" % (n.x, n.y, n.z)


def existing_rows(drafts, by):
    """[(text, [Draft features])] of Existing Drafts, sorted by angle, neutral plane or direction of pull."""
    rows = {}
    for f in drafts:
        angle = filletpm._number(f.Angle.Value) + "°"
        try:
            n, h = _plane_of(f)
            pull = n * -1 if f.Reversed else n
        except Exception:
            n = pull = None
        if by == "Neutral plane":
            if n is None:
                key, text = ("", f.Name), plane_text(f.NeutralPlane) or f.Label
            else:
                flat = n if (n.x, n.y, n.z) > (-n.x, -n.y, -n.z) else n * -1
                key, text = tuple(round(x, 5) + 0.0 for x in (*flat, h * flat.dot(n))), plane_text(f.NeutralPlane)
        elif by == "Direction of pull":
            key = tuple(round(x, 5) + 0.0 for x in pull) if pull is not None else ("", f.Name)
            text = _direction_text(pull) if pull is not None else f.Label
        else:
            key, text = round(f.Angle.Value, 6), angle
        rows.setdefault(key, [text, []])[1].append(f)
    order = sorted(rows, key=lambda k: k if by == "Angle" else rows[k][0])
    return [("%s  (%s)" % (rows[k][0], ", ".join(f.Label for f in rows[k][1])), rows[k][1]) for k in order]


def fill_existing(panel):
    panel.dx_existing.clear()
    for text, drafts in existing_rows(_drafts(panel), panel.dx_sort.currentText()):
        item = QtWidgets.QListWidgetItem(text)
        item.setData(QtCore.Qt.UserRole, [f.Name for f in drafts])
        panel.dx_existing.addItem(item)


def _pick_existing(panel, item):
    drafts = [panel.doc.getObject(n) for n in item.data(QtCore.Qt.UserRole)]
    found = [(f, s) for f in drafts if f is not None for s in _subs(f)]
    if found:
        panel.dx_changing = []
        _take(panel, found)


def apply_add(panel):
    """Apply (Add): keep this draft as its own Undo step and start the next one."""
    if not panel.items or not panel.ok:
        return
    panel.remember()
    panel.doc.commitTransaction()
    try:
        panel.feature.ViewObject.Visibility = True
    except Exception as _fw_err:
        _fw_log("draftxpert.py:432", _fw_err)
    plane = panel.plane
    panel.feature = None
    panel.items = []
    panel.base = panel.body.Tip
    panel.before_tip = panel.body.Tip
    if plane is not None and plane[1]:
        # the neutral face, named on the new tip (the draft may have renumbered it)
        name = filletpm.to_base(panel.base, plane[0], plane[1])
        panel.plane = (panel.base, name) if name else None
    panel.active = "items" if panel.plane is not None else "plane"
    panel.doc.openTransaction("Draft")
    panel._show_base()
    panel.update()


def _commit_and_reopen(panel, text, work):
    panel.doc.commitTransaction()
    panel.doc.openTransaction(text)
    failed = ""
    try:
        good = [f for f in filletpm._features(panel.body) if f.isValid()]
        gone = _lost_picks(panel.doc)
        work()
        panel.doc.recompute()
        broken = [f for f in good if _alive(f) and not f.isValid()]
        broken += [f for f in filletpm._features(panel.body) if f.TypeId == DRAFT and f not in good and not f.isValid()]
        if broken:
            raise RuntimeError("%s cannot be rebuilt with this change. Nothing was changed." % broken[0].Label)
        for name, _field, _sub in sorted(_lost_picks(panel.doc) - gone):    # it would still count as rebuilt
            raise RuntimeError(LOSES % panel.doc.getObject(name).Label)
        panel.doc.commitTransaction()
        panel.dx_changing = []
        panel.dx_new_plane = panel.dx_new_reverse = None
    except Exception as error:
        failed = str(error)
        panel.doc.abortTransaction()
        panel.doc.recompute()
        App.Console.PrintLog("FreeCAD: DraftXpert: %s\n" % error)
    panel.doc.openTransaction("Draft")
    panel.base = panel.body.Tip
    panel.before_tip = panel.body.Tip
    _show_tip(panel)
    fill_existing(panel)
    _fill_change(panel)
    _say(panel, failed, True)


LOSES = "%s would lose a face or edge it was made on. Nothing was changed."


def _lost_picks(doc):
    """{(feature, field, pick)}: the picks FreeCAD has marked as lost ("?Face4")."""
    return {(o.Name, field, s) for o in doc.Objects for field in o.PropertiesList
            if "LinkSub" in o.getTypeIdOfProperty(field) for _target, subs in _Later._read(o, field)
            for s in subs if s.startswith("?")}


def _alive(f):
    try:
        return f.Document is not None and bool(f.Name)
    except ReferenceError:
        return False


def _neutral_for(source, plane):
    """The picked neutral plane as the Draft with this source can use it: a plane, or a face the part
    already had before that Draft."""
    obj, sub = plane
    if not sub:
        if source in obj.OutListRecursive or obj is source:
            raise RuntimeError("%s is made after the draft: pick a plane or a face the part had before it." % obj.Label)
        return obj, [""]
    name = filletpm.to_base(source, obj, sub)
    if name is None:                            # other drafts changed its outline; the plane is what counts
        face = obj.Shape.getElement(sub)
        hits = [i for i, g in enumerate(source.Shape.Faces, 1) if _same_surface(face, g)]
        if hits:
            name = "Face%d" % min(hits, key=lambda i: (source.Shape.Faces[i - 1].CenterOfMass - face.CenterOfMass).Length)
    if name is None:
        raise RuntimeError("That face is not on the part before the draft: pick a plane or a face the part had before it.")
    return source, [name]


class _Follow:
    """The picks later features made on a Draft, found again after its walls moved: a drafted face through
    the pick it came from, any other face by its surface, an edge as the one where the same two faces meet."""

    def __init__(self, f):
        self.draft, self.shape, self.source = f, f.Shape.copy(), f.Base[0].Shape.copy()
        turned = turned_faces(f)
        self.given = {i: given_face(f, g) for i, g in enumerate(f.Shape.Faces, 1) if any(g.isSame(t) for t in turned)}
        # noted now: giving a later feature another BaseFeature moves its picks too, under stale names
        body = f.getParentGeoFeatureGroup()
        self.children = list({o.Name: o for o in f.InList if o is not body}.values())
        self.picks = [(o, field, *found) for o in self.children for field in o.PropertiesList
                      for found in [self._pick(o, field)] if found]

    def _pick(self, child, field):
        """(is it a list, [(object, [names])], the page's own picks) of a link field of child on the draft."""
        if "LinkSub" not in child.getTypeIdOfProperty(field):
            return None
        try:
            value = getattr(child, field)
            many = isinstance(value, list)
            rows = [(o, [subs] if isinstance(subs, str) else list(subs or ()))
                    for o, subs in ((value if many else [value]) if value else ())]
        except Exception:
            return None
        if not any(o is self.draft for o, _ in rows):
            return None
        return many, rows, list(getattr(child, "SWPickedFaces", ()) or ()) if field == "Base" else []

    def onto(self, target, places):
        """{old name: name on target}, for every face and edge; places: {given name: [faces of target it became]}."""
        shape, names, faces = target.Shape, {}, {}
        new_faces = shape.Faces
        centres = [g.CenterOfMass for g in new_faces]
        for i, old in enumerate(self.shape.Faces, 1):
            if self.given.get(i) in places:
                hits = [k for k, g in enumerate(new_faces) if any(g.isSame(t) for t in places[self.given[i]])]
            else:
                like = self.source.getElement(self.given[i]) if self.given.get(i) else old
                hits = [k for k, g in enumerate(new_faces) if _same_surface(like, g)]
                if not hits:            # a round wall trimmed by a moved one: same surface, other size
                    hits = [k for k, g in enumerate(new_faces) if _on_same_curved(like, g)]
            if hits:
                k = min(hits, key=lambda k: (centres[k] - old.CenterOfMass).Length)
                faces[i], names["Face%d" % i] = k, "Face%d" % (k + 1)
        beside, edges = {}, shape.Edges
        for i, old in enumerate(self.shape.Faces, 1):
            for e in old.Edges:
                beside.setdefault(e.hashCode(), []).append((i, e))
        for n, e in enumerate(self.shape.Edges, 1):
            near = {i for i, g in beside.get(e.hashCode(), ()) if g.isSame(e)}
            if len(near) != 2 or not near <= set(faces):
                continue
            a, b = (new_faces[faces[i]] for i in near)
            both = [g for g in a.Edges if any(g.isSame(h) for h in b.Edges)]
            if both:
                g = min(both, key=lambda g: (g.CenterOfMass - e.CenterOfMass).Length)
                names["Edge%d" % n] = "Edge%d" % next(k for k, h in enumerate(edges, 1) if h.isSame(g))
        return names

    def rebase(self, target):
        for child in self.children:
            if getattr(child, "BaseFeature", None) is self.draft:
                child.BaseFeature = target

    def repoint(self, target, names):
        """The later features' picks on the draft go to target under their new names (Base, a sketch's
        plane, a neutral plane, an up-to face...); a pick that cannot be followed keeps its name."""
        from . import filletxpert, persistrefs

        def moved(sub):
            name = sub.split(".")[-1].lstrip("?") if sub else ""
            if not name or name in names:
                return names.get(name, sub)
            try:
                return filletxpert._carried(self.shape, name, target.Shape) or sub
            except Exception:
                return sub

        for child, field, many, rows, own in self.picks:
            try:
                if own:
                    child.SWPickedFaces = [moved(s) for s in own]
                new = [(target, [moved(s) for s in subs]) if o is self.draft else (o, subs) for o, subs in rows]
                setattr(child, field, new if many else new[0])
                persistrefs.forget(child, field)        # moved on purpose: this is the pick from now on
            except Exception as _fw_err:
                _fw_log("draftxpert.py:repoint %s.%s" % (child.Name, field), _fw_err)


class _Later:
    """The picks of every feature after a Draft on one another (the Draft's own go with _Follow). They are
    named through the Draft: once its faces are divided anew FreeCAD marks them lost ("?Face4"), and a
    later Draft then leaves that wall upright and still counts as rebuilt."""

    def __init__(self, f):
        from . import persistrefs
        body = f.getParentGeoFeatureGroup()
        chain = filletpm._features(body)
        self.doc, self.body, self.rows = f.Document, body, []
        self.shapes = {o.Name: o.Shape.copy() for o in chain[chain.index(f) + 1:]}
        for child in f.Document.Objects:
            if child is body:
                continue
            for field in child.PropertiesList:
                if "LinkSub" not in child.getTypeIdOfProperty(field):
                    continue
                rows = self._read(child, field)
                if any(o.Name in self.shapes and subs for o, subs in rows):
                    self.rows.append((child, field, rows))
                    persistrefs.forget(child, field)    # an edge moves on purpose now: not a lost pick

    @staticmethod
    def _read(child, field):
        try:
            value = getattr(child, field)
            return [(o, [subs] if isinstance(subs, str) else list(subs or ()))
                    for o, subs in ((value if isinstance(value, list) else [value]) if value else ()) if o is not None]
        except Exception:
            return []

    def mend(self):
        """Lost picks found again, in the order the features are rebuilt. Everything after a mended feature is
        rebuilt before the next one is looked at: its faces get other names again, and a pick mended on the
        features as they were before that would be lost once more."""
        order = {o.Name: i for i, o in enumerate(self.body.Group)}
        rows = sorted((r for r in self.rows if _alive(r[0])), key=lambda r: order.get(r[0].Name, len(order)))
        for _round in range(2 * len(rows)):
            for child, field, before in rows:
                if self._mend(child, field, before):
                    self.doc.recompute()
                    break
            else:
                return

    def _mend(self, child, field, before):
        """True when a pick of this field was lost and is found again."""
        from . import persistrefs
        persistrefs.forget(child, field)
        now = self._read(child, field)
        was = {s.split(".")[-1].lstrip("?") for _, subs in before for s in subs if s.startswith("?")}
        found, new = False, []
        for o, subs in now:
            shape, names = self.shapes.get(o.Name), []
            for s in subs:
                name = s.split(".")[-1].lstrip("?")
                if s.startswith("?") and shape is not None and name not in was:
                    s, found = self._again(child, shape, o.Shape, name), True
                names.append(s)
            new.append((o, names))
        if found:
            setattr(child, field, new if isinstance(getattr(child, field), list) else new[0])
        return found

    def _again(self, child, old, new, name):
        found = None
        if name.startswith("Face"):
            found = self._face(old, new, int(name[4:]))
        elif name.startswith("Edge"):
            edge = old.getElement(name)
            near = [self._face(old, new, i) for i, g in enumerate(old.Faces, 1) if any(e.isSame(edge) for e in g.Edges)]
            if len(near) == 2 and None not in near:
                a, b = (new.Faces[i - 1] for i in near)
                both = [g for g in a.Edges if any(g.isSame(h) for h in b.Edges)]
                if both:
                    g = min(both, key=lambda g: (g.CenterOfMass - edge.CenterOfMass).Length)
                    found = next(i for i, h in enumerate(new.Edges, 1) if h.isSame(g))
        if found is None:
            raise RuntimeError(LOSES % child.Label)
        return name[:4] + str(found)

    @staticmethod
    def _face(old, new, index):
        """The number in new of old's face: on the same surface, or (a wall that leans anew) the same number."""
        face, faces = old.Faces[index - 1], new.Faces
        hits = [i for i, g in enumerate(faces, 1) if _same_surface(face, g) or _on_same_curved(face, g)]
        if hits:
            return min(hits, key=lambda i: (faces[i - 1].CenterOfMass - face.CenterOfMass).Length)
        if len(faces) != len(old.Faces) or type(faces[index - 1].Surface) is not type(face.Surface):
            return None
        turn = _middle_normal(face).getAngle(_middle_normal(faces[index - 1]))
        return index if turn < 1.0 else None


def _middle_normal(face):
    a, b, c, d = face.ParameterRange
    return face.normalAt(0.5 * (a + b), 0.5 * (c + d))


def _on_same_curved(a, b):
    """The same curved surface under two faces: a point inside b lies on a's surface and leans the same way."""
    try:
        if type(a.Surface) is not type(b.Surface) or type(a.Surface).__name__ == "Plane":
            return False
        turn, gap = _apart(a, b)
        return turn < 1e-6 and gap < 1e-6
    except Exception:
        return False


def _places(f):
    """{given name: [faces it became]} of a Draft."""
    out = {}
    for g in turned_faces(f):
        out.setdefault(given_face(f, g), []).append(g)
    return out


def _delete_draft(f):
    body, base, follow = f.getParentGeoFeatureGroup(), f.BaseFeature, _Follow(f)
    follow.rebase(base)
    follow.repoint(base, follow.onto(base, {}))
    if body.Tip is f:
        body.Tip = base
    body.removeObject(f)
    f.Document.removeObject(f.Name)


def _keep_only(f, subs):
    """The Draft keeps these faces; its page shows them as picked, with no propagation to bring others back."""
    f.Base = (f.Base[0], subs)
    if "SWFacePropagation" in f.PropertiesList:
        f.SWFacePropagation = "None"
        f.SWPickedFaces = subs


def change_faces(f, subs, angle, plane=None, reverse=None):
    """Drafts the faces subs of the Draft f anew (None: remove their draft). Returns the Draft they are in."""
    from . import filletxpert
    keep = [s for s in _subs(f) if s not in subs]
    if angle is None:
        if not keep:
            _delete_draft(f)
        else:
            follow = _Follow(f)
            _keep_only(f, keep)
            f.Document.recompute([f])
            follow.repoint(f, follow.onto(f, _places(f)))
        return None
    if not keep:
        if plane is not None:
            reverse = reversed_on_page(f) if reverse is None else reverse
            f.NeutralPlane = _neutral_for(f.Base[0], plane)
        f.Angle = angle
        if reverse is not None:
            f.Reversed = reversed_on_page(f, on=reverse)
        return f
    doc, body, source = f.Document, f.getParentGeoFeatureGroup(), f.Base[0]
    was_tip, follow = body.Tip is f, _Follow(f)
    neutral = _neutral_for(source, plane) if plane is not None else f.NeutralPlane
    if reverse is None:
        reverse = reversed_on_page(f)
    _keep_only(f, keep)
    doc.recompute([f])
    names = [filletpm.to_base(f, source, s) or filletxpert._carried(source.Shape, s, f.Shape) for s in subs]
    if None in names:
        raise RuntimeError("One of the faces could not be found again on %s." % f.Label)
    new = doc.addObject(DRAFT, "Draft")
    body.insertObject(new, f, True)
    new.BaseFeature = f
    new.Base = (f, names)
    new.NeutralPlane = neutral
    new.Angle = angle
    new.Reversed = reversed_on_page(new, on=reverse)
    follow.rebase(new)
    if was_tip:
        body.Tip = new
    try:
        new.Label = filletpm._next_label(doc, "Draft", new)
    except Exception as _fw_err:
        _fw_log("draftxpert.py:label", _fw_err)
    doc.recompute([new])
    if new.isValid():
        places = dict(zip(subs, (_places(new).get(n, []) for n in names)))
        for sub, faces in _places(f).items():       # the faces that stayed: on the new Draft, where they are now
            places[sub] = [g for g in new.Shape.Faces if any(_same_surface(g, k) or _on_same_curved(k, g) for k in faces)]
        follow.repoint(new, follow.onto(new, places))
    f.ViewObject.Visibility = False
    new.ViewObject.Visibility = True
    return new


def _place_in_tree(f):
    return f.getParentGeoFeatureGroup().Group.index(f)


def change_drafts(panel):
    if not panel.dx_changing:
        _say(panel, "Pick the drafted faces to change.", True)
        return
    value, plane, reverse = panel.dx_angle.value(), panel.dx_new_plane, panel.dx_new_reverse
    targets = _grouped(panel)

    def work():
        for f, subs in sorted(targets, key=lambda x: -_place_in_tree(x[0])):     # the last Draft first: it renames nothing before it
            later = _Later(f)
            change_faces(f, subs, value, plane, reverse)
            panel.doc.recompute()
            later.mend()
    _commit_and_reopen(panel, "Change Drafts", work)


def remove_drafts(panel):
    if not panel.dx_changing:
        _say(panel, "Pick the drafted faces to remove the draft from.", True)
        return
    targets = _grouped(panel)

    def work():
        for f, subs in sorted(targets, key=lambda x: -_place_in_tree(x[0])):
            later = _Later(f)
            change_faces(f, subs, None)
            panel.doc.recompute()
            later.mend()
    _commit_and_reopen(panel, "Remove Drafts", work)
