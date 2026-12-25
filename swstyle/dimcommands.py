# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Dimensions/Relations commands that FreeCAD lacks, as FreeCAD commands.

- SWStyle_FullyDefineSketch: the Fully Define Sketch PropertyManager.
  Entities to Fully Define (all, or the picked ones), Relations (which kinds,
  Select All), Dimensions (horizontal and vertical scheme: Baseline, Chain or
  Ordinate; the datum for each, the sketch origin unless a point or line is
  picked into the box; placement above or below, right or left of the sketch).
  Calculate adds them; Calculate again starts over; the check keeps them (and
  calculates first if that was not done), the cross takes them back.
- SWStyle_AutoInsertDimension: dimensions only, at once, with the last Fully
  Define choices; one Undo takes them back.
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

from . import viewpixel
import math
import re

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtGui, QtWidgets

from . import contextbar, dimtools, relationspm, sketchtoolpm

Qt = QtCore.Qt
PARAMS = "User parameter:BaseApp/Preferences/Mod/FreeWorks/FullyDefine"


def _params():
    return App.ParamGet(PARAMS)


def _status(text):
    try:
        Gui.getMainWindow().statusBar().showMessage(text, 8000)
    except Exception as _fw_err:
        _fw_log("dimcommands.py:46", _fw_err)


def _picked_geometry(sketch):
    """Own geometry ids of the picked sketch elements (a picked point counts for its curve)."""
    out = []
    for item in relationspm.items_of(sketch, relationspm.picked_subs(sketch)):
        if item.geo >= 0 and item.geo not in out:
            out.append(item.geo)
    return out


# --------------------------------------------------------------------------- Fully Define page
class DatumBox(QtWidgets.QListWidget):
    """A one-entry pick box; light blue while it takes the next pick."""

    def __init__(self, page, parent):
        super().__init__(parent)
        self.page = page
        self.value = dimtools.ORIGIN
        self.setFixedHeight(24)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setObjectName("SWDatum")

    def set_value(self, value):
        self.value = value
        self.clear()
        self.addItem(sketchtoolpm.point_name(self.page.sketch, *value))

    def set_active(self, on):
        self.setObjectName("SWSelectedEntities" if on else "SWDatum")
        self.style().unpolish(self)
        self.style().polish(self)

    def mousePressEvent(self, event):
        self.page.activate_box(self)
        super().mousePressEvent(event)


class FullyDefinePage(sketchtoolpm.ToolPage):
    TITLE = "Fully Define Sketch"
    ICON = "DIMENSIONS_FULLY_DEFINE_SKETCH"
    PIXMAP = "Constraint_Lock"

    def build(self):
        p = _params()
        self._calculated = False
        self._active_box = None
        # Entities to Fully Define
        g = self.group("Entities to Fully Define")
        self.all_entities = QtWidgets.QRadioButton("All entities in sketch", g.body)
        self.selected_entities = QtWidgets.QRadioButton("Selected entities", g.body)
        self.all_entities.setChecked(True)
        self.entity_list = QtWidgets.QListWidget(g.body)
        self.entity_list.setObjectName("SWSelectedEntities")
        self.entity_list.setFixedHeight(70)
        self.entity_list.setEnabled(False)
        self.selected_entities.toggled.connect(self._entities_mode)
        self.calc = QtWidgets.QPushButton("Calculate", g.body)
        self.calc.setObjectName("SWFullyDefineCalculate")
        self.calc.clicked.connect(self._calc_clicked)
        for w in (self.all_entities, self.selected_entities, self.entity_list, self.calc):
            g.content.addWidget(w)
        # Relations
        self.relations_group = g = self.group("Relations")
        self.relations_on = QtWidgets.QCheckBox("Relations", g.body)
        self.relations_on.setChecked(p.GetBool("Relations", True))
        g.content.addWidget(self.relations_on)
        self.relation_boxes = self.toggles(g, dimtools.RELATIONS, relationspm.relation_icon,
                                           lambda key: p.GetBool("Relation" + key, True))
        self.select_all = QtWidgets.QCheckBox("Select All", g.body)
        self.select_all.setChecked(all(b.isChecked() for b in self.relation_boxes.values()))
        self.select_all.toggled.connect(self._select_all)
        g.content.addWidget(self.select_all)
        # SolidWorks has both (tester SK9-16): Deselect All clears every relation type
        self.deselect_all = QtWidgets.QCheckBox("Deselect All", g.body)
        self.deselect_all.setChecked(not any(b.isChecked() for b in self.relation_boxes.values()))
        self.deselect_all.toggled.connect(self._deselect_all)
        g.content.addWidget(self.deselect_all)
        for b in self.relation_boxes.values():
            b.toggled.connect(self._relation_toggled)
        self.relations_on.toggled.connect(self._relations_enabled)
        self._relations_enabled(self.relations_on.isChecked())
        # Dimensions
        self.dimensions_group = g = self.group("Dimensions")
        self.dimensions_on = QtWidgets.QCheckBox("Dimensions", g.body)
        self.dimensions_on.setChecked(p.GetBool("Dimensions", True))
        g.content.addWidget(self.dimensions_on)
        g.content.addWidget(QtWidgets.QLabel("Horizontal Dimensions Scheme:", g.body))
        self.h_scheme = self._scheme(g, p.GetString("HorizontalScheme", "Baseline"))
        g.content.addWidget(QtWidgets.QLabel("Datum - Vertical Model Edge, Model Vertex, Vertical Line or Point:", g.body))
        self.h_datum = DatumBox(self, g.body)
        self.h_datum.set_value(dimtools.ORIGIN)
        g.content.addWidget(self.h_datum)
        g.content.addWidget(QtWidgets.QLabel("Vertical Dimensions Scheme:", g.body))
        self.v_scheme = self._scheme(g, p.GetString("VerticalScheme", "Baseline"))
        g.content.addWidget(QtWidgets.QLabel("Datum - Horizontal Model Edge, Model Vertex, Horizontal Line or Point:", g.body))
        self.v_datum = DatumBox(self, g.body)
        self.v_datum.set_value(dimtools.ORIGIN)
        g.content.addWidget(self.v_datum)
        g.content.addWidget(QtWidgets.QLabel("Dimension placement:", g.body))
        self.above = QtWidgets.QRadioButton("Above sketch", g.body)
        self.below = QtWidgets.QRadioButton("Below sketch", g.body)
        self.right = QtWidgets.QRadioButton("Right of sketch", g.body)
        self.left = QtWidgets.QRadioButton("Left of sketch", g.body)
        for pair in ((self.above, self.below), (self.right, self.left)):
            group = QtWidgets.QButtonGroup(self)    # two choices, not one among four
            for b in pair:
                group.addButton(b)
                g.content.addWidget(b)
        (self.above if p.GetInt("HorizontalSide", 1) > 0 else self.below).setChecked(True)
        (self.right if p.GetInt("VerticalSide", 1) > 0 else self.left).setChecked(True)
        for label in g.body.findChildren(QtWidgets.QLabel):
            label.setWordWrap(True)
        self.dimensions_on.toggled.connect(self._dimensions_enabled)
        self._dimensions_enabled(self.dimensions_on.isChecked())
        self.observer = sketchtoolpm.PickObserver(self)
        Gui.Selection.addObserver(self.observer)
        picked = _picked_geometry(self.sketch)
        if picked:
            self.selected_entities.setChecked(True)
        self.selection_changed()

    def _scheme(self, g, current):
        box = QtWidgets.QComboBox(g.body)
        box.addItems(list(dimtools.SCHEMES))
        box.setCurrentText(current if current in dimtools.SCHEMES else "Baseline")
        g.content.addWidget(box)
        return box

    def _entities_mode(self, on):
        self.entity_list.setEnabled(on)
        if on:
            self.activate_box(None)

    def _select_all(self, on):
        if getattr(self, "_syncing", False):
            return
        self._syncing = True
        for b in self.relation_boxes.values():
            b.setChecked(on)
        self._syncing = False
        self._relation_toggled()

    def _deselect_all(self, on):
        if getattr(self, "_syncing", False) or not on:
            return
        self._syncing = True
        for b in self.relation_boxes.values():
            b.setChecked(False)
        self._syncing = False
        self._relation_toggled()

    def _relation_toggled(self, *args):
        if getattr(self, "_syncing", False) or not hasattr(self, "deselect_all"):
            return
        states = [b.isChecked() for b in self.relation_boxes.values()]
        self._syncing = True
        self.select_all.setChecked(all(states))
        self.deselect_all.setChecked(not any(states))
        self._syncing = False

    def _relations_enabled(self, on):
        for b in list(self.relation_boxes.values()) + [self.select_all, getattr(self, "deselect_all", self.select_all)]:
            b.setEnabled(on)

    def _dimensions_enabled(self, on):
        for w in (self.h_scheme, self.v_scheme, self.h_datum, self.v_datum, self.above, self.below,
                  self.right, self.left):
            w.setEnabled(on)

    def activate_box(self, box):
        """A datum box takes the next pick; None gives picks back to the entity list."""
        for b in (self.h_datum, self.v_datum):
            b.set_active(b is box)
        self._active_box = box

    # ------------------------------------------------------------------ picks
    def picked(self, sub):
        box = self._active_box
        if box is None:
            self.selection_changed()
            return
        item = sketchtoolpm.item_of(self.sketch, sub)
        if item is None:
            return
        if item.root or (item.geo, item.pos) == dimtools.ORIGIN:
            value = dimtools.ORIGIN
        elif item.pos in (1, 2, 3):
            value = (item.geo, item.pos)
        elif item.kind == "line" and item.geo >= 0:
            value = (item.geo, 1)      # a line as datum: its points share the coordinate that counts
        else:
            return
        box.set_value(value)
        self.activate_box(None)
        try:
            Gui.Selection.clearSelection()
        except Exception as _fw_err:
            _fw_log("dimcommands.py:246", _fw_err)

    def selection_changed(self):
        if self._active_box is not None:
            return
        self.entity_list.clear()
        names = relationspm._entity_names(self.sketch.Geometry)
        for g in _picked_geometry(self.sketch):
            if 0 <= g < len(names):
                self.entity_list.addItem(names[g])

    # ------------------------------------------------------------------ work
    def options(self):
        relations = [k for k, b in self.relation_boxes.items() if b.isChecked()] \
            if self.relations_on.isChecked() else []
        entities = _picked_geometry(self.sketch) if self.selected_entities.isChecked() else None
        return dict(relations=relations, dimensions=self.dimensions_on.isChecked(), entities=entities,
                    h_scheme=self.h_scheme.currentText(), v_scheme=self.v_scheme.currentText(),
                    h_datum=self.h_datum.value, v_datum=self.v_datum.value,
                    h_side=1 if self.above.isChecked() else -1, v_side=1 if self.right.isChecked() else -1)

    def remember(self):
        p = _params()
        p.SetBool("Relations", self.relations_on.isChecked())
        p.SetBool("Dimensions", self.dimensions_on.isChecked())
        for k, b in self.relation_boxes.items():
            p.SetBool("Relation" + k, b.isChecked())
        p.SetString("HorizontalScheme", self.h_scheme.currentText())
        p.SetString("VerticalScheme", self.v_scheme.currentText())
        p.SetInt("HorizontalSide", 1 if self.above.isChecked() else -1)
        p.SetInt("VerticalSide", 1 if self.right.isChecked() else -1)

    def _calc_clicked(self):
        """SolidWorks: Calculate, then the same button reads Undo and takes the result away."""
        if self._calculated:
            self.undo_work()
            sketchtoolpm._refresh(self.sketch)
            self._calculated = False
            self.calc.setText("Calculate")
            self.show_note("", False)
            return
        self.calculate()

    def calculate(self):
        options = self.options()
        if options["entities"] is not None and not options["entities"]:
            self.show_note("Pick the sketch entities to fully define, or choose All entities in sketch.", True)
            return
        self.undo_work()        # Calculate again starts from the sketch as it was
        self.begin()
        try:
            result = dimtools.fully_define(self.sketch, **options)
        except Exception as error:
            self.undo_work()
            self.show_note("Could not fully define the sketch: %s" % error, True)
            return
        sketchtoolpm._refresh(self.sketch)
        self._calculated = True
        self.calc.setText("Undo")
        self.remember()
        text = dimtools.describe(result)
        self.show_note(text, result.get("over", False))
        _status(text)

    def finish(self):
        if not self._calculated:
            self.calculate()

    def closing(self):
        try:
            Gui.Selection.removeObserver(self.observer)
        except Exception as _fw_err:
            _fw_log("dimcommands.py:318", _fw_err)
        self.observer.page = None


# --------------------------------------------------------------------------- Scan Equal page
def equal_sets(sketch, lengths=True, radii=True):
    """[(label, [geo...])]: lines of one length and arcs and circles of one radius not yet all equal."""
    sk = dimtools.Sketch(sketch)
    names = relationspm._entity_names(sketch.Geometry)
    out = []
    for group in dimtools.equal_groups(sk, lengths, radii):
        if _all_equal(sketch, group):
            continue
        first = group[0]
        if sk.kinds[first] == "line":
            value = "length %s" % _mm(dimtools._direction(sk, first)[1])
        else:
            value = "radius %s" % _mm(sk.geos[first].Radius)
        label = "%s (%s)" % (", ".join(names[g] for g in group), value)
        out.append((label, group))
    return out


def _mm(value):
    return ("%.3f" % value).rstrip("0").rstrip(".") + " mm"


def _all_equal(sketch, group):
    """True when Equal relations already tie the whole group together."""
    parent = {g: g for g in group}

    def find(g):
        while parent[g] != g:
            g = parent[g]
        return g
    for c in sketch.Constraints:
        if c.Type == "Equal" and c.First in parent and c.Second in parent:
            parent[find(c.First)] = find(c.Second)
    return len({find(g) for g in group}) == 1


def set_equal(sketch, group):
    """Adds the Equal relations a set needs; the number kept."""
    kept = 0
    for g in group[1:]:
        if dimtools.attempt(sketch, dimtools._constraint("Equal", group[0], g)) is not None:
            kept += 1
    return kept


class ScanEqualPage(sketchtoolpm.ToolPage):
    TAKES_PICKS = True      # a running sketch tool ends when it opens (sketchtoolpm.end_running_tool)
    TITLE = "Scan Equal"
    ICON = "DIMENSIONS_SCAN_EQUAL"
    PIXMAP = "Constraint_EqualLength"

    def build(self):
        g = self.group("Search")
        self.lengths = QtWidgets.QCheckBox("Equal lengths", g.body)
        self.radii = QtWidgets.QCheckBox("Equal radii", g.body)
        self.lengths.setChecked(True)
        self.radii.setChecked(True)
        self.scan = QtWidgets.QPushButton("Scan", g.body)
        self.scan.setObjectName("SWScanEqualScan")
        self.scan.clicked.connect(self.rescan)
        for w in (self.lengths, self.radii, self.scan):
            g.content.addWidget(w)
        g = self.group("Results")
        self.results = QtWidgets.QListWidget(g.body)
        self.results.setObjectName("SWScanEqualResults")
        self.results.setMinimumHeight(110)
        self.results.setWordWrap(True)
        self.results.currentRowChanged.connect(self._show_set)
        g.content.addWidget(self.results)
        row = QtWidgets.QHBoxLayout()
        self.set_one = QtWidgets.QPushButton("Set Equal", g.body)
        self.set_all = QtWidgets.QPushButton("Set All Equal", g.body)
        self.set_one.clicked.connect(self.equal_current)
        self.set_all.clicked.connect(self.equal_all)
        row.addWidget(self.set_one)
        row.addWidget(self.set_all)
        g.content.addLayout(row)
        self.sets = []
        self.rescan()

    def rescan(self):
        self.sets = equal_sets(self.sketch, self.lengths.isChecked(), self.radii.isChecked())
        self.results.clear()
        for label, group in self.sets:
            self.results.addItem(label)
        self.set_one.setEnabled(bool(self.sets))
        self.set_all.setEnabled(bool(self.sets))
        if self.sets:
            self.results.setCurrentRow(0)
            self.show_note("")
        else:
            self.show_note("No more entities of equal length or radius.")

    def _show_set(self, row):
        try:
            Gui.Selection.clearSelection()
            if 0 <= row < len(self.sets):
                for g in self.sets[row][1]:
                    Gui.Selection.addSelection(self.doc.Name, self.sketch.Name, "Edge%d" % (g + 1))
        except Exception as _fw_err:
            _fw_log("dimcommands.py:422", _fw_err)

    def _apply(self, groups):
        self.begin()
        kept = sum(set_equal(self.sketch, group) for group in groups)
        sketchtoolpm._refresh(self.sketch)
        self.rescan()
        text = "Added %d Equal relation%s." % (kept, "" if kept == 1 else "s")
        if not kept:
            text = "The sketch takes no more Equal relations there (they would over-define it)."
        self.show_note(text, not kept)
        _status(text)

    def equal_current(self):
        row = self.results.currentRow()
        if 0 <= row < len(self.sets):
            self._apply([self.sets[row][1]])

    def equal_all(self):
        self._apply([group for _, group in self.sets])

    def closing(self):
        try:
            Gui.Selection.clearSelection()
        except Exception as _fw_err:
            _fw_log("dimcommands.py:447", _fw_err)


# --------------------------------------------------------------------------- Baseline, Chain, Ordinate
def _target_point(sketch, item):
    """The point a pick is measured at: a vertex itself, a circle's or arc's centre, a line's start."""
    if item.root:
        return dimtools.ORIGIN
    if item.pos in (1, 2, 3):
        return (item.geo, item.pos)
    if item.geo >= 0:
        kind = dimtools._kind(sketch.Geometry[item.geo])
        if kind in ("circle", "arc", "ellipse", "conic_arc"):
            return (item.geo, 3)
        if kind == "line":
            return (item.geo, 1)
    if item.geo in (dimtools.H_AXIS, dimtools.V_AXIS):
        return dimtools.ORIGIN
    return None


def _line_direction(sketch, item):
    """'x' for a vertical line (it measures across, horizontally), 'y' for a horizontal one."""
    if item.pos != relationspm.NONE:
        return None
    if item.geo == dimtools.V_AXIS:
        return "x"
    if item.geo == dimtools.H_AXIS:
        return "y"
    if item.geo >= 0 and dimtools._kind(sketch.Geometry[item.geo]) == "line":
        a, b = sketch.getPoint(item.geo, 1), sketch.getPoint(item.geo, 2)
        return "x" if abs(b.x - a.x) <= abs(b.y - a.y) else "y"
    return None


def place_dimension(sketch, axis, a, b, stack):
    """A horizontal (x) or vertical (y) dimension from point a to point b at the geometry's own
    value, stacked outward; driven when driving would over-define. (index, driven) or None."""
    pa, pb = sketch.getPoint(*a), sketch.getPoint(*b)
    value = (pb.x - pa.x) if axis == "x" else (pb.y - pa.y)
    if abs(value) < dimtools.LENGTH_TOL:
        return None
    c = dimtools._distance(axis, a, b, value)
    try:
        index = sketch.addConstraint(c)
    except Exception:
        return None
    driven = False
    _, bad = dimtools.state(sketch)
    if bad:
        sketch.setDriving(index, False)     # SolidWorks makes it a driven (reference) dimension
        sketch.solve()
        driven = True
    sk = dimtools.Sketch(sketch)
    size, _ = sk.size()
    gap = max(size * 0.08, 2.0)
    c = sketch.Constraints[index]
    p1, p2 = sketch.getPoint(c.First, c.FirstPos), sketch.getPoint(c.Second, c.SecondPos)
    if axis == "x":
        want = (max(p1.y, p2.y) - min(p1.y, p2.y)) + gap * stack
        want = want if p2.y >= p1.y else want
    else:
        want = -((max(p1.x, p2.x) - min(p1.x, p2.x)) + gap * stack)
    try:
        sketch.setLabelDistance(index, want)
    except Exception as _fw_err:
        _fw_log("dimcommands.py:513", _fw_err)
    return index, driven


class RunningDimensionPage(sketchtoolpm.ToolPage):
    """Baseline: every pick is dimensioned from the first one. Chain: each pick from the one before.
    Ordinate: as Baseline, all from the zero point, the labels in one row (FreeCAD has no
    ordinate dimension: the values show as dimensions from the zero point)."""

    TAKES_PICKS = True      # a running sketch tool ends when it opens (sketchtoolpm.end_running_tool)

    MODE = "Baseline"

    def build(self):
        self.base = None
        self.axis = None
        self.stack = 0
        self.made = []
        g = self.group("Message")
        self.message = QtWidgets.QLabel(g.body)
        self.message.setWordWrap(True)
        g.content.addWidget(self.message)
        g = self.group("Direction")
        self.horizontal = QtWidgets.QRadioButton("Horizontal", g.body)
        self.vertical = QtWidgets.QRadioButton("Vertical", g.body)
        self.horizontal.setChecked(self.AXIS != "y")
        self.vertical.setChecked(self.AXIS == "y")
        for b in (self.horizontal, self.vertical):
            g.content.addWidget(b)
        g = self.group("Dimensions")
        self.list = QtWidgets.QListWidget(g.body)
        self.list.setObjectName("SWSelectedEntities")
        self.list.setFixedHeight(90)
        g.content.addWidget(self.list)
        self.observer = sketchtoolpm.PickObserver(self)
        Gui.Selection.addObserver(self.observer)
        self._prompt()
        for sub in relationspm.picked_subs(self.sketch)[:1]:
            QtCore.QTimer.singleShot(0, lambda s=sub: self.picked(s))

    AXIS = None

    def _prompt(self):
        if self.base is None:
            first = {"Baseline": "the baseline", "Chain": "where the chain starts",
                     "Ordinate": "the zero point"}[self.MODE]
            self.message.setText("Select %s: a line, point, circle or arc." % first)
        else:
            self.message.setText("Select the entities to dimension. The check mark or Esc ends the tool.")

    def picked(self, sub):
        item = sketchtoolpm.item_of(self.sketch, sub)
        try:
            Gui.Selection.clearSelection()
        except Exception as _fw_err:
            _fw_log("dimcommands.py:566", _fw_err)
        if item is None:
            return
        point = _target_point(self.sketch, item)
        if point is None:
            self.show_note("That entity cannot be dimensioned this way.", True)
            return
        if self.base is None:
            self.base = point
            direction = _line_direction(self.sketch, item)
            if direction is not None:
                (self.horizontal if direction == "x" else self.vertical).setChecked(True)
            self.show_note("")
            self._prompt()
            return
        axis = "x" if self.horizontal.isChecked() else "y"
        self.begin()
        self.stack += 1
        made = place_dimension(self.sketch, axis, self.base, point,
                               1 if self.MODE == "Ordinate" else self.stack)
        sketchtoolpm._refresh(self.sketch)
        if made is None:
            self.stack -= 1
            self.show_note("Nothing to measure: that point is level with the last one.", True)
            return
        index, driven = made
        c = self.sketch.Constraints[index]
        self.made.append(index)
        self.list.addItem("%s%s" % (_mm(abs(c.Value)), " (driven)" if driven else ""))
        self.show_note("Driven: a driving dimension would over-define the sketch." if driven else "")
        if self.MODE == "Chain":
            self.base = point

    def selection_changed(self):
        pass

    def closing(self):
        try:
            Gui.Selection.removeObserver(self.observer)
        except Exception as _fw_err:
            _fw_log("dimcommands.py:606", _fw_err)
        self.observer.page = None


class BaselinePage(RunningDimensionPage):
    TITLE = "Baseline Dimension"
    MODE = "Baseline"
    ICON = "DIMENSIONS_BASELINE"
    PIXMAP = "Constraint_HorizontalDistance"


class ChainPage(RunningDimensionPage):
    TITLE = "Chain Dimension"
    MODE = "Chain"
    ICON = "DIMENSIONS_CHAIN"
    PIXMAP = "Constraint_HorizontalDistance"


class OrdinatePage(RunningDimensionPage):
    TITLE = "Ordinate Dimension"
    MODE = "Ordinate"
    ICON = "DIMENSIONS_ORDINATE"
    PIXMAP = "Constraint_HorizontalDistance"


class HorizontalOrdinatePage(OrdinatePage):
    TITLE = "Horizontal Ordinate Dimension"
    AXIS = "x"


class VerticalOrdinatePage(OrdinatePage):
    TITLE = "Vertical Ordinate Dimension"
    AXIS = "y"
    PIXMAP = "Constraint_VerticalDistance"


# --------------------------------------------------------------------------- Angular Running, Symmetric
# --------------------------------------------------------------------------- Linear Diameter, Chamfer
def add_kept(sketch, constraint):
    """Adds a dimension; driven (reference) when driving it would over-define. (index, driven) or None."""
    try:
        index = sketch.addConstraint(constraint)
    except Exception:
        return None
    _, bad = dimtools.state(sketch)
    if bad:
        sketch.setDriving(index, False)
        sketch.solve()
        return index, True
    return index, False


def _line_angle(sketch, g):
    a, b = sketch.getPoint(g, 1), sketch.getPoint(g, 2)
    return math.atan2(b.y - a.y, b.x - a.x)


def _is_line(sketch, g):
    if g in (dimtools.H_AXIS, dimtools.V_AXIS):
        return True
    return g >= 0 and dimtools._kind(sketch.Geometry[g]) == "line"


def _degrees(rad):
    return ("%.2f" % math.degrees(rad)).rstrip("0").rstrip(".") + "\u00b0"


class PickDimensionPage(sketchtoolpm.ToolPage):
    """A page that takes a first pick (the reference) and then dimensions each further pick."""

    TAKES_PICKS = True      # a running sketch tool ends when it opens (sketchtoolpm.end_running_tool)

    FIRST = "the reference"
    NEXT = "Select the entities to dimension. The check mark or Esc ends the tool."

    def build(self):
        self.base = None
        self.made = []
        g = self.group("Message")
        self.message = QtWidgets.QLabel(g.body)
        self.message.setWordWrap(True)
        g.content.addWidget(self.message)
        g = self.group("Dimensions")
        self.list = QtWidgets.QListWidget(g.body)
        self.list.setObjectName("SWSelectedEntities")
        self.list.setFixedHeight(90)
        g.content.addWidget(self.list)
        self.observer = sketchtoolpm.PickObserver(self)
        Gui.Selection.addObserver(self.observer)
        self._prompt()
        for sub in relationspm.picked_subs(self.sketch)[:1]:
            QtCore.QTimer.singleShot(0, lambda s=sub: self.picked(s))

    def _prompt(self):
        self.message.setText(("Select %s." % self.FIRST) if self.base is None else self.NEXT)

    def picked(self, sub):
        item = sketchtoolpm.item_of(self.sketch, sub)
        try:
            Gui.Selection.clearSelection()
        except Exception as _fw_err:
            _fw_log("dimcommands.py:705", _fw_err)
        if item is None:
            return
        if self.base is None:
            if self.take_base(item):
                self.show_note("")
            self._prompt()
            return
        self.begin()
        text = self.dimension(item)
        sketchtoolpm._refresh(self.sketch)
        if text:
            self.list.addItem(text)
        self._prompt()

    def report(self, made, text):
        """List text for what dimension() made, and the note about driven ones."""
        if made is None:
            return None
        index, driven = made
        self.made.append(index)
        self.show_note("Driven: a driving dimension would over-define the sketch." if driven else "")
        return text + (" (driven)" if driven else "")

    def take_base(self, item):
        return False

    def dimension(self, item):
        return None

    def selection_changed(self):
        pass

    def closing(self):
        try:
            Gui.Selection.removeObserver(self.observer)
        except Exception as _fw_err:
            _fw_log("dimcommands.py:742", _fw_err)
        self.observer.page = None


class AngularRunningPage(PickDimensionPage):
    """SolidWorks' Angular Running Dimension: the first line is 0 degrees; every further line gets
    its angle from it, counter-clockwise, 0 to 360."""

    TITLE = "Angular Running Dimension"
    ICON = "DIMENSIONS_ANGULAR_RUNNING"
    PIXMAP = "Constraint_InternalAngle"
    FIRST = "the line that is 0 degrees"
    NEXT = "Select the lines to dimension; each angle runs from the first line."

    def take_base(self, item):
        if item.pos != relationspm.NONE or not _is_line(self.sketch, item.geo):
            self.show_note("Angular Running Dimension starts from a line.", True)
            return False
        self.base = item.geo
        return True

    def dimension(self, item):
        if item.pos != relationspm.NONE or not _is_line(self.sketch, item.geo) or item.geo == self.base:
            self.show_note("Select a line.", True)
            return None
        angle = (_line_angle(self.sketch, item.geo) - _line_angle(self.sketch, self.base)) % (2 * math.pi)
        if angle < 1e-9:
            self.show_note("That line runs at 0 degrees: nothing to dimension.", True)
            return None
        made = add_kept(self.sketch, dimtools._constraint("Angle", self.base, item.geo, angle))
        if made is not None:
            try:
                self.sketch.setLabelDistance(made[0], 8.0 + 3.0 * len(self.made))
            except Exception as _fw_err:
                _fw_log("dimcommands.py:776", _fw_err)
        return self.report(made, _degrees(angle))


def _mirror(point, a, b):
    d = b - a
    t = (point - a).dot(d) / d.dot(d)
    foot = a + d * t
    return foot * 2 - point


class SymmetricDiameterPage(PickDimensionPage):
    """SolidWorks' Symmetric Linear Diameter Dimension: pick the centerline, then entities; each
    gets its full width across the centerline (twice its distance), as on a revolve profile.
    FreeCAD measures it to a construction point mirrored over the centerline."""

    TITLE = "Symmetric Linear Diameter Dimension"
    ICON = "DIMENSIONS_SYMMETRIC_DIAMETER"
    PIXMAP = "Constraint_Symmetric"
    FIRST = "the centerline (a line or an axis)"
    NEXT = "Select the points, lines or circles to dimension across the centerline."

    def take_base(self, item):
        if item.pos != relationspm.NONE or not _is_line(self.sketch, item.geo):
            self.show_note("Symmetric Linear Diameter starts from a centerline.", True)
            return False
        self.base = item.geo
        return True

    def _axis_points(self):
        if self.base == dimtools.H_AXIS:
            return App.Vector(0, 0, 0), App.Vector(1, 0, 0)
        if self.base == dimtools.V_AXIS:
            return App.Vector(0, 0, 0), App.Vector(0, 1, 0)
        return self.sketch.getPoint(self.base, 1), self.sketch.getPoint(self.base, 2)

    def dimension(self, item):
        point = _target_point(self.sketch, item)
        if point is None or point[0] == self.base or point == dimtools.ORIGIN:
            self.show_note("Select a point, line or circle beside the centerline.", True)
            return None
        import Part
        a, b = self._axis_points()
        p = self.sketch.getPoint(*point)
        m = _mirror(p, a, b)
        width = (m - p).Length
        if width < dimtools.LENGTH_TOL:
            self.show_note("That point is on the centerline.", True)
            return None
        mirror = self.sketch.addGeometry(Part.Point(m), True)
        self.sketch.addConstraint(dimtools._constraint("Symmetric", point[0], point[1], mirror, 1, self.base))
        made = add_kept(self.sketch, dimtools._constraint("Distance", point[0], point[1], mirror, 1, width))
        return self.report(made, "\u00d8" + _mm(width))


class ChamferDimensionPage(PickDimensionPage):
    """SolidWorks' Chamfer Dimension: pick the chamfer line, then the line next to it; the chamfer
    gets its distance along that line and its angle to it, "5 x 45 degrees" (FreeCAD shows the
    two as separate dimensions). On a corner that is not square the distance is the chamfer's length."""

    TITLE = "Chamfer Dimension"
    ICON = "DIMENSIONS_CHAMFER"
    PIXMAP = "Sketcher_CreateChamfer"
    FIRST = "the chamfer line"
    NEXT = "Select the line next to the chamfer."

    def take_base(self, item):
        if item.pos != relationspm.NONE or item.geo < 0 or not _is_line(self.sketch, item.geo):
            self.show_note("Select the chamfer: a sketch line.", True)
            return False
        self.base = item.geo
        return True

    def _shared(self, a, b):
        sk = self.sketch
        for i in (1, 2):
            for j in (1, 2):
                if (sk.getPoint(a, i) - sk.getPoint(b, j)).Length < 1e-6:
                    return i, j
        return None

    def _line_at(self, point, skip):
        """A sketch line other than skip with an end at point."""
        sk = self.sketch
        for g, geo in enumerate(sk.Geometry):
            if g in skip or dimtools._kind(geo) != "line":
                continue
            for j in (1, 2):
                if (sk.getPoint(g, j) - point).Length < 1e-6:
                    return g
        return None

    def dimension(self, item):
        sk = self.sketch
        chamfer, other = self.base, item.geo
        if item.pos != relationspm.NONE or other < 0 or not _is_line(sk, other) or other == chamfer:
            self.show_note("Select the sketch line next to the chamfer.", True)
            return None
        shared = self._shared(chamfer, other)
        if shared is None:
            self.show_note("That line does not meet the chamfer.", True)
            return None
        i, j = shared
        # the chamfer's angle to the picked line: acute, as SolidWorks shows it
        u = sk.getPoint(chamfer, 3 - i) - sk.getPoint(chamfer, i)       # along the chamfer, away from the line
        v = sk.getPoint(other, 3 - j) - sk.getPoint(other, j)           # along the line, away from the chamfer
        acute = math.pi - math.acos(max(-1.0, min(1.0, u.dot(v) / (u.Length * v.Length))))
        # FreeCAD's angle from the picked line's direction to the chamfer's (the drawn one: nothing moves)
        value = (_line_angle(sk, chamfer) - _line_angle(sk, other)) % (2 * math.pi)
        far = self._line_at(sk.getPoint(chamfer, 3 - i), (chamfer, other))
        if far is not None and abs(dimtools._angle_between(v, sk.getPoint(far, 2) - sk.getPoint(far, 1))
                                   - math.pi / 2) < dimtools.ANGLE_TOL:
            leg = u.Length * math.cos(acute)
            first = add_kept(sk, dimtools._constraint("Distance", chamfer, i, far, leg))
        else:
            leg = u.Length
            first = add_kept(sk, dimtools._constraint("Distance", chamfer, leg))
        second = add_kept(sk, dimtools._constraint("Angle", other, chamfer, value))
        self.base = None        # the next chamfer starts over
        driven = any(m is not None and m[1] for m in (first, second))
        for m in (first, second):
            if m is not None:
                self.made.append(m[0])
        self.show_note("Driven: a driving dimension would over-define the sketch." if driven else "")
        return "%s x %s%s" % (_mm(leg), _degrees(acute), " (driven)" if driven else "")


# --------------------------------------------------------------------------- Dynamic Mirror
MIRROR_TOGETHER = True
_TAKES = {"Symmetric": 2, "Coincident": 2, "PointOnObject": 1, "Equal": 1}      # freedom each takes away


def _corners(sketch):
    """find((geometry, point)): the same answer for points held together: by Coincident, or by a Tangent or Perpendicular
    of two ends, as in a slot."""
    corner = {}

    def find(p):
        while p in corner:
            p = corner[p]
        return p
    for c in sketch.Constraints:
        if c.Type == "Coincident" or c.Type in ("Tangent", "Perpendicular") and c.FirstPos in (1, 2) and c.SecondPos in (1, 2):
            p, q = find((c.First, c.FirstPos)), find((c.Second, c.SecondPos))
            if p != q:
                corner[p] = q
    return find


def _tie(sketch, ties, joins, goal=None):
    """Adds what holds the mirrored copies: each only when it takes away freedom and over-defines nothing, the same ones
    as dimtools.attempt gives one after the other. That solves the whole sketch twice for each (80 lines: 10 s), so
    several are tried at once; when they do not all hold, fewer, down to one.
    goal: the freedom when every copy is held. FreeCAD's solver now and then calls a tie needless that is not, and
    takes the same one a moment later: with freedom left over the refused ones are tried again."""
    if not MIRROR_TOGETHER:
        for k, tie in enumerate(ties):
            dimtools.attempt(sketch, tie)
            if k in joins:
                dimtools.attempt(sketch, joins[k])
        return
    free, bad = dimtools.state(sketch)
    if bad:
        return                  # over-defined before: no tie would hold
    find, held = _corners(sketch), set()
    at, many, stale, refused = 0, 4, False, []
    while at < len(ties) and free > 0:
        some, new, k = [], set(), at
        while k < len(ties) and len(some) < many and not (some and k in joins):
            tie = ties[k]
            pair = tie.Type == "Symmetric" and (find((tie.First, tie.FirstPos)), find((tie.Second, tie.SecondPos)))
            if not pair or (pair not in held and pair not in new):      # else a corner whose other line has its tie already
                some.append(k)
                if pair:
                    new.add(pair)
            k += 1
            if some and some[-1] in joins:
                break
        if not some:
            break
        first = len(sketch.Constraints)
        try:
            sketch.addConstraint([ties[n] for n in some])
            after, bad = dimtools.state(sketch)
            good = not bad and (after < free if len(some) == 1 else
                                free - after == sum(_TAKES[ties[n].Type] for n in some))
        except Exception as _fw_err:
            _fw_log("dimcommands.py:mirror ties", _fw_err)
            good = False
        if good:
            free, stale = after, False
            held |= new
            if some[0] in joins and dimtools.attempt(sketch, joins[some[0]], free) is not None:
                free = sketch.DoF       # nothing held the shared point on the mirror line: off it the copy is no mirror image
            at, many = k, min(2 * many, 256)
            continue
        dimtools._drop(sketch, range(first, len(sketch.Constraints)))
        stale = True
        if len(some) > 1:
            many = max(1, len(some) // 2)
            continue
        if some[0] in joins:
            sketch.solve()
            stale = False
            if dimtools.attempt(sketch, joins[some[0]], free) is not None:
                free = sketch.DoF
        else:
            refused.append(ties[some[0]])
        at = some[0] + 1
    if stale:
        sketch.solve()
    for tie in refused * 2:
        if goal is None or sketch.DoF <= goal:
            break
        dimtools.attempt(sketch, tie, sketch.DoF)


def whole_curves(sketch, geos):
    """geos, with the curve in place of its own construction: a spline's points and control circles, an ellipse's axes
    and foci. FreeCAD copies none of these without the curve, and answers with an entity that was there before."""
    owner = {c.First: c.Second for c in sketch.Constraints if c.Type == "InternalAlignment" and c.Second >= 0}
    return list(dict.fromkeys(owner.get(g, g) for g in geos))


_AXES = (("EllipseMajorDiameter", 0.0), ("EllipseMinorDiameter", math.pi / 2))


def _ellipse_axes(sketch, g):
    """[major, minor]: the axis lines of ellipse (or elliptic arc) g; hidden helpers where it shows none."""
    import Part
    import Sketcher
    from .fwsketch import helpers as _helpers
    from .paramedit import _ellipse_members
    members, lines = _ellipse_members(sketch, g), []
    e = sketch.Geometry[g]
    e = getattr(e, "Ellipse", e)
    for role, u in _AXES:
        line = members.get(role)
        if line is None:
            line = _helpers.add_helper(sketch, Part.LineSegment(e.value(u), e.value(u + math.pi)), "ellmirror", 2)
            sketch.addConstraint([Sketcher.Constraint("InternalAlignment:" + role, line, g)])
        lines.append(line)
    return lines


def _ellipse_ties(sketch, g, c, a, b, axis, group):
    """The Symmetric relation between an ellipse or elliptic arc and its copy. It is a named group, so one row that is
    deleted as one: both ends of one axis, the length of the other, and for an arc the way from the centre to each end.
    None of it is there twice: what is needless the solver tells only roughly on an ellipse. An arc's end on the mirror
    line stays there, so its copy ends in the same place."""
    import Part
    import Sketcher
    from .fwsketch import helpers as _helpers

    def image(g, pos):
        return _mirror(sketch.getPoint(g, pos), a, b)

    def away(g, pos):
        return (sketch.getPoint(g, pos) - image(g, pos)).Length

    def match(g, pos, c):
        return min((1, 2), key=lambda k: (sketch.getPoint(c, k) - image(g, pos)).Length)
    # an axis with an end on the mirror line holds nothing there: the other one then
    (one, one_c), (other, other_c) = sorted(zip(_ellipse_axes(sketch, g), _ellipse_axes(sketch, c)),
                                            key=lambda p: -min(away(p[0], 1), away(p[0], 2)))
    ties = [dimtools._constraint("Symmetric", one, k, one_c, match(one, k, one_c), axis) for k in (1, 2)]
    ties.append(dimtools._constraint("Equal", other, other_c))
    held = []
    for pos in () if dimtools._kind(sketch.Geometry[g]) == "ellipse" else (1, 2):
        way = _helpers.add_helper(sketch, Part.LineSegment(sketch.getPoint(c, 3), image(g, pos)), "ellway", 3)
        if away(g, pos) < 1e-7:
            held.append(dimtools._constraint("PointOnObject", g, pos, axis))
            end = Sketcher.Constraint("Coincident", way, 2, g, pos)
        else:
            end = dimtools._constraint("Symmetric", g, pos, way, 2, axis)
        sketch.addConstraint([Sketcher.Constraint("Coincident", way, 1, c, 3), end])
        ties.append(Sketcher.Constraint("PointOnObject", c, match(g, pos, c), way))
    for k, tie in enumerate(ties):
        tie.Name = "%sS%d_%d" % (relationspm.GROUP_PREFIX, group, k)
    return held + ties


def _arc_tie(sketch, g, c, a, b, axis):
    """What holds the size of c, the copy of the arc g, when both ends are tied. With Equal its centre fits on either side
    of its ends, so a copy could turn over when a size changed; near half a circle the radius hardly changes with the
    centre, and at half a circle not at all. A hidden line goes from an end of the copy to where the centre belongs, and
    the centre stays on it. Where both ends are close together (a short arc, a nearly full circle) that line says no more
    than the ends do, and Equal is the one that holds."""
    import Part
    import Sketcher
    if abs(math.sin((sketch.Geometry[g].LastParameter - sketch.Geometry[g].FirstParameter) / 2)) < 0.2:
        return dimtools._constraint("Equal", g, c)
    from .fwsketch import helpers as _helpers
    centre = sketch.getPoint(g, 3)
    image = _mirror(centre, a, b)
    way = _helpers.add_helper(sketch, Part.LineSegment(sketch.getPoint(c, 1), image), "arcway", 3)
    end = (Sketcher.Constraint("Coincident", way, 2, g, 3) if (centre - image).Length < 1e-7 else
           dimtools._constraint("Symmetric", g, 3, way, 2, axis))
    sketch.addConstraint([Sketcher.Constraint("Coincident", way, 1, c, 1), end])
    return Sketcher.Constraint("PointOnObject", c, 3, way)


def _free_group(sketch):
    """The number of the next group of Symmetric relations (relationspm._name_group)."""
    found = [re.match(relationspm.GROUP_PREFIX + r"S(\d+)_", k.Name) for k in sketch.Constraints if k.Name]
    return max([int(m.group(1)) for m in found if m], default=-1) + 1


# What FreeCAD's mirror copies among the copies, beside their Coincident corners
_FOLLOWS = frozenset(("Distance", "DistanceX", "DistanceY", "Radius", "Diameter", "Angle", "Equal", "Parallel", "Perpendicular",
                      "Tangent", "Horizontal", "Vertical", "PointOnObject", "Symmetric", "Block", "Weight"))


def _leave_to_ties(sketch, first):
    """Takes out the sizes and relations the copies (constraints from first on) got from FreeCAD's mirror. A copy has
    them from its original through Symmetric. With both, one Symmetric was one too many and was left out: the copy of
    a line with a length followed at one end only. Corners stay, also those that Tangent or Perpendicular made."""
    from .fwsketch import helpers as _helpers
    out, corners, ids = [], [], _helpers.helper_ids(sketch)
    arcs = set(i for i, g in enumerate(sketch.Geometry) if dimtools._kind(g) in ("arc", "conic_arc"))
    for i, c in enumerate(sketch.Constraints):
        if i < first or _helpers.refers_to_helper(sketch, c, ids):
            continue
        if c.Type in _FOLLOWS:
            out.append(i)
            if c.Type in ("Tangent", "Perpendicular") and c.FirstPos in (1, 2) and c.SecondPos in (1, 2):
                corners.append(dimtools._constraint("Coincident", c.First, c.FirstPos, c.Second, c.SecondPos))
        elif c.Type == "Coincident" and ((c.First in arcs and c.FirstPos == 3) or (c.Second in arcs and c.SecondPos == 3)):
            out.append(i)       # an arc's ends and size are tied, and its centre with them
    if out:
        sketch.delConstraints(out)
    if corners:
        find = _corners(sketch)
        sketch.addConstraint([c for c in corners if find((c.First, c.FirstPos)) != find((c.Second, c.SecondPos))])


def mirror_entities(sketch, geos, axis, pairs=None, move=False):
    """Mirrored copies of geos about the line axis, tied to the originals with Symmetric (and Equal
    for circles) so they stay mirrored. The copies' ids. pairs (a dict) is given every original and its
    copy, also a curve's own points and axes and the hidden helpers. move: the caller deletes the
    originals, so the copies keep the sizes and relations FreeCAD copied, and nothing ties them."""
    if not geos:
        return []
    geos = whole_curves(sketch, geos)
    from .fwsketch import helpers as _helpers
    geos = _helpers.with_helpers(sketch, geos)       # an arc slot's centre line comes along (reviewer 11-19)
    first_geo = sketch.GeometryCount
    first_con = sketch.ConstraintCount
    # fix271: a spline's own points and control polygon come along and are mirrored too, so the copy
    # follows when the original is reshaped (only its ends were tied: a bare copy kept its old shape)
    asked = list(geos)
    inner = []
    for c in sketch.Constraints:
        if c.Type == "InternalAlignment" and c.Second in asked and c.First not in asked and c.First not in inner:
            inner.append(c.First)
    geos = asked + inner
    free, bad = dimtools.state(sketch)
    made = sketch.addSymmetric(list(geos), axis, 0)
    if not move and not bad:                        # (over-defined already: no tie would hold)
        _leave_to_ties(sketch, first_con)
    elif move:
        # a line's typed angle to the horizontal turned the copy back to it: nativepms._carry_relations puts them back turned
        angles = [i for i, c in enumerate(sketch.Constraints) if i >= first_con and c.Type == "Angle" and c.Third in (None, -2000)
                  and (c.Second not in (None, -2000) or dimtools._kind(sketch.Geometry[c.First]) == "line")]
        if angles:
            sketch.delConstraints(angles)
    # FreeCAD copies the hidden relations too: a block's hold left the copy rigid with nothing to
    # show or remove it (reviewer 11-19); a helper's are kept and hidden again below
    try:
        stray = [i for i in range(first_con, sketch.ConstraintCount) if sketch.getVirtualSpace(i)
                 and not _helpers.refers_to_helper(sketch, sketch.Constraints[i])]
        if stray:
            sketch.delConstraints(stray)
    except Exception as _fw_err:
        _fw_log("dimcommands.py:mirror hidden", _fw_err)
    # FreeCAD copies Horizontal and Vertical when any such relation names the mirror line, also one between its end and a
    # point (an end snapped onto a circle's quadrant). About a slanting line the copy is not level, and to make it so the
    # solver turned the mirror line and moved the original.
    if axis >= 0 and not any(c.Type in ("Horizontal", "Vertical") and c.First == axis and c.Second == -2000
                             for c in sketch.Constraints[:first_con]):
        level = [i for i, c in enumerate(sketch.Constraints) if i >= first_con and c.Type in ("Horizontal", "Vertical")]
        if level:
            sketch.delConstraints(level)
    # an ellipse's typed size sits on a hidden axis line and came along: the copy has its size from the original
    sizes = [i for i, c in enumerate(sketch.Constraints) if i >= first_con and c.Type == "Distance" and c.FirstPos == 0
             and _helpers.tag_of(sketch.Geometry[c.First]) and _helpers.tag_of(sketch.Geometry[c.First])[0] == "ellsize"]
    if sizes:
        sketch.delConstraints(sizes)
    copies = list(made) if isinstance(made, (tuple, list)) else list(range(len(sketch.Geometry) - len(geos),
                                                                           len(sketch.Geometry)))
    if pairs is not None:
        pairs.update(zip(geos, copies))
    if move:
        _helpers.hide_new(sketch, first_geo)
        return copies[:len(asked)]
    a, b = _axis_ends(sketch, axis)
    owners = set(c.Second for c in sketch.Constraints if c.Type == "InternalAlignment" and c.First in inner)
    ties, joins, group = [], {}, None       # joins: which tie -> the relation in its place when that one cannot be had
    owner, curves = {c.First: c.Second for c in sketch.Constraints if c.Type == "InternalAlignment"}, {}
    for g, c in zip(geos, copies):
        if g in owners and dimtools._kind(sketch.Geometry[g]) == "spline":
            continue  # fix271: its control polygon is held below, so its ends need nothing more
        if g in owner:
            if type(sketch.Geometry[g]).__name__ != "Circle":
                continue  # a knot point follows its spline, an axis its ellipse
            if (sketch.getPoint(g, 3) - _mirror(sketch.getPoint(g, 3), a, b)).Length < 1e-7:    # on the mirror line, as below
                joins[len(ties)] = dimtools._constraint("PointOnObject", c, 3, axis)
                tie = dimtools._constraint("Coincident", g, 3, c, 3)
            else:
                tie = dimtools._constraint("Symmetric", g, 3, c, 3, axis)
            if curves.get(owner.get(g)) is None:
                curves[owner.get(g)] = group = _free_group(sketch) if group is None else group + 1
            tie.Name = "%sS%d_%d" % (relationspm.GROUP_PREFIX, curves[owner.get(g)], len(ties))     # one row for the spline
            ties.append(tie)
            ties.append(dimtools._constraint("Equal", g, c))  # same weight
            continue
        kind = dimtools._kind(sketch.Geometry[g])
        positions = dimtools._positions(kind)
        if type(sketch.Geometry[g]).__name__ in ("Ellipse", "ArcOfEllipse"):
            group = _free_group(sketch) if group is None else group + 1
            ties += _ellipse_ties(sketch, g, c, a, b, axis, group)
            continue
        # an arc: both ends, then Equal holds the radius; centre-first left one end of the copy free (tester SK9-10: only
        # the centre and one pair of ends were Symmetric), and the centre after them is one relation too many
        order = {"arc": (1, 2), "conic_arc": (1, 2, 3)}.get(kind, positions)
        for pos in order:
            target = _mirror(sketch.getPoint(g, pos), a, b)
            match = min(positions, key=lambda q: (sketch.getPoint(c, q) - target).Length)
            if (sketch.getPoint(g, pos) - target).Length < 1e-7:
                # fix273: a point on the mirror line is its own mirror: SolidWorks joins the copy there
                # (a Symmetric of two points in one place held nothing: the copy stayed Under Defined)
                joins[len(ties)] = dimtools._constraint("PointOnObject", c, match, axis)
                ties.append(dimtools._constraint("Coincident", g, pos, c, match))
                continue
            ties.append(dimtools._constraint("Symmetric", g, pos, c, match, axis))
        if kind == "arc":
            ties.append(_arc_tie(sketch, g, c, a, b, axis))
        elif kind == "circle":
            ties.append(dimtools._constraint("Equal", g, c))
    _tie(sketch, ties, joins, free)
    _helpers.hide_new(sketch, first_geo)
    _one_symbol(sketch, first_con)
    return copies[:len(asked)]


def _one_symbol(sketch, first):
    """A curve and its copy have one Symmetric relation: of the group that holds them only the first is drawn."""
    groups = {}
    for i, c in enumerate(sketch.Constraints):
        if i >= first and c.Name.startswith(relationspm.GROUP_PREFIX + "S"):
            groups.setdefault(c.Name.rpartition("_")[0], []).append(i)
    hide = [i for members in groups.values() for i in members[1:]]
    if groups:
        sketch.setVirtualSpace([members[0] for members in groups.values()], False)
    if hide:
        sketch.setVirtualSpace(hide, True)


def _axis_ends(sketch, axis):
    if axis == dimtools.H_AXIS:
        return App.Vector(0, 0, 0), App.Vector(1, 0, 0)
    if axis == dimtools.V_AXIS:
        return App.Vector(0, 0, 0), App.Vector(0, 1, 0)
    return sketch.getPoint(axis, 1), sketch.getPoint(axis, 2)


def _on_axis(sketch, g, a, b):
    """True when the geometry lies on the mirror line (its copy would be itself)."""
    kind = dimtools._kind(sketch.Geometry[g])
    pts = [sketch.getPoint(g, p) for p in dimtools._positions(kind)]
    return bool(pts) and kind in ("line", "point") and all((_mirror(p, a, b) - p).Length < 1e-6 for p in pts)


DM_SYMBOLS = "FwDynamicMirrorSymbols"      # Sketcher/General, on by default


def mirror_symbols_on():
    """SOLIDWORKS shows symmetry symbols (two short ticks across the line) at both ends of the
    mirror line while Dynamic Mirror is on. On by default (User parameter .../Sketcher/General,
    FwDynamicMirrorSymbols; Options > Sketch)."""
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/Sketcher/General").GetBool(DM_SYMBOLS, False)
    except Exception:
        return False


def _edge_rgb():
    """The colour sketch edges are drawn in while editing (View > EditedEdgeColor)."""
    try:
        v = App.ParamGet("User parameter:BaseApp/Preferences/View").GetUnsigned("EditedEdgeColor", 0xFFFFFFFF)
        return ((v >> 24) & 255) / 255.0, ((v >> 16) & 255) / 255.0, ((v >> 8) & 255) / 255.0
    except Exception:
        return 1.0, 1.0, 1.0


def mirror_symbol_segments(a, b, pixel):
    """The symmetry symbols for mirror line a-b (sketch points), pixel = sketch units per logical
    pixel: at each end two ticks across the line, 10 px long, 3 px apart, starting 6 px in from the
    end. [(p, q)] in sketch coordinates."""
    d = b - a
    n = d.Length
    if n < 1e-9 or pixel <= 0.0:
        return []
    u = App.Vector(d.x / n, d.y / n, 0)
    w = App.Vector(-u.y, u.x, 0)
    inset = min(6.0 * pixel, n / 4.0)
    gap = min(3.0 * pixel, n / 8.0)
    half = 5.0 * pixel
    out = []
    for end, inward in ((a, u), (b, -u)):
        for k in (0, 1):
            c = end + inward * (inset + k * gap)
            out.append((c - w * half, c + w * half))
    return out


class _MirrorSymbols:
    """The coin lines of the symmetry symbols in the view the sketch is edited in."""

    def __init__(self):
        self.view = self.root = self.co = self.ls = None

    def show(self, sketch, axis):
        try:
            if axis is None or axis < 0 or axis >= len(sketch.Geometry):
                self.hide()
                return
            view = Gui.ActiveDocument.ActiveView if Gui.ActiveDocument else None
            if view is None:
                return
            if self.view is not view:
                self.hide()
                from pivy import coin
                self.root = coin.SoSeparator()
                col = coin.SoBaseColor()
                col.rgb = _edge_rgb()
                style = coin.SoDrawStyle()
                ratio = Gui.getMainWindow().devicePixelRatioF() if Gui.getMainWindow() else 1.0
                style.lineWidth = 1.5 * ratio
                self.co = coin.SoCoordinate3()
                self.ls = coin.SoLineSet()
                for node in (col, style, self.co, self.ls):
                    self.root.addChild(node)
                view.getSceneGraph().addChild(self.root)
                self.view = view
            a, b = sketch.getPoint(axis, 1), sketch.getPoint(axis, 2)
            m = sketch.getGlobalPlacement()
            ga, gb = m.multVec(a), m.multVec(b)
            pa, pb = viewpixel.on_screen(view, ga), viewpixel.on_screen(view, gb)
            ratio = Gui.getMainWindow().devicePixelRatioF() if Gui.getMainWindow() else 1.0
            pix = math.hypot(pb[0] - pa[0], pb[1] - pa[1]) / ratio
            pixel = (b - a).Length / pix if pix > 1e-6 else 0.0
            pts = []
            for p, q in mirror_symbol_segments(a, b, pixel):
                pts += [tuple(m.multVec(p)), tuple(m.multVec(q))]
            self.co.point.setValues(0, len(pts), pts)
            self.co.point.setNum(len(pts))
            self.ls.numVertices.setValues(0, len(pts) // 2, [2] * (len(pts) // 2))
            self.ls.numVertices.setNum(len(pts) // 2)
            self.count = len(pts) // 2
        except Exception as _fw_err:
            _fw_log("dimcommands.py: mirror symbols", _fw_err)

    def hide(self):
        try:
            if self.view is not None and self.root is not None:
                self.view.getSceneGraph().removeChild(self.root)
        except Exception as _fw_err:
            _fw_log("dimcommands.py: mirror symbols off", _fw_err)
        self.view = self.root = self.co = self.ls = None
        self.count = 0


class DynamicMirror(QtCore.QObject):
    """SolidWorks' Dynamic Mirror Entities: with a line picked as the mirror, everything sketched
    afterwards gets a mirrored copy, tied to it by Symmetric relations. FreeCAD's sketch tools keep
    the newest entity for their next click, so the copy appears as soon as the tool is done with
    it (the tool ends, or Esc) rather than while the pointer still drags. The command again, or
    leaving the sketch, turns it off."""

    def __init__(self):
        super().__init__()
        self.sketch = None
        self.axis = None
        self.count = 0
        self.made = set()           # fix268: the copies made since start (a chain's copies are joined)
        self.symbols = _MirrorSymbols()
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(200)
        self.timer.timeout.connect(self.tick)

    def active(self):
        return self.sketch is not None

    def start(self, sketch, axis):
        self.sketch, self.axis = sketch, axis
        self.count = len(sketch.Geometry)
        self.made = set()
        if mirror_symbols_on():
            self.symbols.show(sketch, axis)
        self.timer.start()
        _status("Dynamic Mirror Entities is on: what you sketch is mirrored about the picked line. "
                "Click Dynamic Mirror again to stop.")

    def stop(self, quiet=False):
        self.timer.stop()
        self.symbols.hide()
        self.sketch = self.axis = None
        if not quiet:
            _status("Dynamic Mirror Entities is off.")

    def tick(self):
        sketch = self.sketch
        try:
            alive_sketch = sketch is not None and sketch.isValid() if hasattr(sketch, "isValid") else sketch is not None
        except Exception:
            alive_sketch = False
        if not alive_sketch or contextbar.sketch_in_edit() is not sketch:
            self.stop()
            return
        if mirror_symbols_on():
            self.symbols.show(sketch, self.axis)    # follows zoom and a moved mirror line
        elif self.symbols.view is not None:
            self.symbols.hide()
        n = len(sketch.Geometry)
        if n < self.count:
            self.count = n          # something was deleted: count from here
            return
        if n == self.count:
            return
        shell = sketchtoolpm._shell()
        if shell is not None and contextbar.tool_running(shell) and not _placed_as_drawn():
            return                  # the tool still works on its newest entity
        if self.axis >= n:
            self.stop()
            return
        a, b = _axis_ends(sketch, self.axis)
        new = [g for g in range(self.count, n) if g != self.axis and not _on_axis(sketch, g, a, b)]
        doc = sketch.Document
        doc.openTransaction("Dynamic Mirror Entities")
        try:
            copies = mirror_entities(sketch, new, self.axis)
            _join_copies(sketch, copies, self.made)
            self.made.update(copies)
            doc.commitTransaction()
        except Exception as error:
            doc.abortTransaction()
            App.Console.PrintWarning("FreeCAD: Dynamic Mirror: %s\n" % error)
        sketchtoolpm._refresh(sketch)
        self.count = len(sketch.Geometry)


def _join_copies(sketch, copies, made):
    """fix268: a segment mirrored on its own gets a copy whose end lies on the previous copy's end;
    as SolidWorks the copies join there (Coincident in place of that point's Symmetric, which the
    join already gives), so the mirrored half is one chain."""
    for c in copies:
        if dimtools._kind(sketch.Geometry[c]) not in ("line", "arc"):
            continue
        for pos in (1, 2):
            p = sketch.getPoint(c, pos)
            other = None
            for o in sorted(made):
                if o >= len(sketch.Geometry) or dimtools._kind(sketch.Geometry[o]) not in ("line", "arc"):
                    continue
                for q in (1, 2):
                    if (sketch.getPoint(o, q) - p).Length < 1e-6:
                        other = (o, q)
                        break
                if other:
                    break
            if other is None:
                continue
            sym = [i for i, k in enumerate(sketch.Constraints) if k.Type == "Symmetric" and
                   ((k.First == c and k.FirstPos == pos) or (k.Second == c and k.SecondPos == pos))]
            try:
                if sym:
                    sketch.delConstraint(sym[-1])
                sketch.addConstraint(dimtools._constraint("Coincident", other[0], other[1], c, pos))
            except Exception as _fw_err:
                _fw_log("dimcommands.py: join copies", _fw_err)
    try:
        sketch.solve()
    except Exception as _fw_err:
        _fw_log("dimcommands.py: join solve", _fw_err)


def _placed_as_drawn():
    """fix268: FreeWorks' Line tool writes each segment for good on its click (its own undo step),
    so SolidWorks' Dynamic Mirror copy can follow each segment while the tool goes on (it waited
    for Esc). Other tools keep their newest entity until they are done."""
    try:
        from .fwsketch import tool as fwtool
        t = fwtool.active()
        return t is not None and any(k.__name__ == "LineTool" for k in type(t).__mro__)
    except Exception as _fw_err:
        _fw_log("dimcommands.py: placed as drawn", _fw_err)
        return False


_dynamic_mirror = None


def dynamic_mirror():
    global _dynamic_mirror
    if _dynamic_mirror is None:
        _dynamic_mirror = DynamicMirror()
    return _dynamic_mirror


class DynamicMirrorPage(PickDimensionPage):
    """Asks for the mirror line when Dynamic Mirror starts with nothing picked."""

    TITLE = "Mirror"
    ICON = "SKETCH_DYNAMIC_MIRROR"
    PIXMAP = "Sketcher_Symmetry"
    FIRST = "a centerline or line to mirror about"

    def build(self):
        super().build()
        self.list.parentWidget().parentWidget().hide()      # no Dimensions group here

    def take_base(self, item):
        if item.pos != relationspm.NONE or not _is_line(self.sketch, item.geo):
            self.show_note("Select a centerline or line.", True)
            return False
        sketch, axis = self.sketch, item.geo
        QtCore.QTimer.singleShot(0, lambda: (self.accept(), dynamic_mirror().start(sketch, axis)))
        return True


# --------------------------------------------------------------------------- Instant2D
INSTANT2D = "Instant2D"
LINEAR = ("Distance", "DistanceX", "DistanceY")
RADIAL = ("Radius", "Diameter")


def instant2d_on():
    return _params().GetBool(INSTANT2D, True)       # on in a new profile, as in SolidWorks


def _nice_step(size):
    """The ruler step for a pointer move of size mm: 1, 2 or 5 times a power of ten."""
    if size <= 0:
        return 1.0
    power = 10 ** math.floor(math.log10(size))
    for m in (1, 2, 5, 10):
        if size <= m * power:
            return m * power
    return 10 * power


class Instant2D(QtCore.QObject):
    """SolidWorks' Instant2D: with it on, dragging a dimension in the sketch changes its value
    instead of moving its text. The value follows the pointer along what the dimension measures,
    in steps that suit the zoom (Ctrl: no steps), the status bar shows it, Esc while dragging puts
    it back, and each drag is one Undo. A click without a drag selects the dimension as before."""

    def __init__(self):
        super().__init__()
        self.widgets = []
        self.drag = None
        self.swallow = False        # a drag that was refused: the rest of its press is not FreeCAD's either
        self.index = -1             # the dimension under the pointer
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self.attach)

    def start(self):
        self.timer.start()
        self.attach()

    def attach(self):
        """Watch the 3D view while a sketch is edited and Instant2D is on."""
        want = []
        if instant2d_on() and contextbar.sketch_in_edit() is not None:
            shell = sketchtoolpm._shell()
            view = shell.view_widget() if shell is not None else None
            if view is not None and sketchtoolpm.alive(view):
                want = [view.viewport()] if hasattr(view, "viewport") and view.viewport() is not None else [view]
        if want == self.widgets:
            return
        for w in self.widgets:
            if sketchtoolpm.alive(w):
                w.removeEventFilter(self)
        self.widgets = want
        for w in want:
            w.installEventFilter(self)

    # ------------------------------------------------------------------ geometry
    def _view(self):
        try:
            return Gui.ActiveDocument.ActiveView
        except Exception:
            return None

    def _sketch_point(self, widget, pos):
        """The pointer in the sketch's own coordinates."""
        view = self._view()
        ratio = widget.devicePixelRatioF() if hasattr(widget, "devicePixelRatioF") else 1.0
        x, y = pos.x() * ratio, (widget.height() - pos.y()) * ratio
        from .fwsketch.toolbase import sketch_point
        return sketch_point(self.sketch, view, int(round(x)), int(round(y)))

    def _pixel_size(self, widget, pos):
        a = self._sketch_point(widget, pos)
        b = self._sketch_point(widget, QtCore.QPoint(pos.x() + 1, pos.y()))
        return max((b - a).Length, 1e-9)

    def _hovered(self):
        """(index, constraint) of the driving dimension under the pointer, else None."""
        sketch = contextbar.sketch_in_edit()
        if sketch is None:
            return None
        try:
            pre = Gui.Selection.getPreselection()
            full = list(getattr(pre, "SubElementNames", ()))
            subs = [sub.split(".")[-1] for sub in full]
            obj = pre.Object
        except Exception:
            return None
        if obj is None:
            return None
        if obj.Name != sketch.Name:
            # a sketch in a Body (or Part) is preselected through its container: Body + "Sketch.Constraint3"
            subs = [sub.split(".")[-1] for sub in full if len(sub.split(".")) > 1 and sub.split(".")[-2] == sketch.Name]
            if not subs:
                return None
        for sub in subs:
            if sub.startswith("Constraint"):
                try:
                    index = int(sub[len("Constraint"):]) - 1
                    c = sketch.Constraints[index]
                except (ValueError, IndexError):
                    return None
                if c.Driving and c.Type in LINEAR + RADIAL + ("Angle",):
                    return sketch, index, c
        return None

    def _ends(self, c):
        """The two points (sketch x, y) a linear dimension measures between, as FreeCAD draws it, or None."""
        sk, V = self.sketch, App.Vector
        flat = lambda q: V(q.x, q.y, 0)
        kind = lambda g: type(sk.Geometry[g]).__name__ if g >= 0 else "LineSegment"
        round_ = ("Circle", "ArcOfCircle")
        if c.Second == -2000:
            if c.FirstPos != 0 or kind(c.First) != "LineSegment":
                return None                              # an arc's length has no straight way to pull
            p1, p2 = flat(sk.getPoint(c.First, 1)), flat(sk.getPoint(c.First, 2))
        elif c.Type == "Distance" and (c.FirstPos == 0 or c.SecondPos == 0):
            from . import dimensionpm
            if dimensionpm._edge_offset(sk, self.index)[1]:
                return None                              # shown to the far side of a circle
            sides = []
            for g, pos in ((c.First, c.FirstPos), (c.Second, c.SecondPos)):
                if pos:
                    sides.append(("at", flat(sk.getPoint(g, pos)), 0.0))
                elif kind(g) in round_:
                    sides.append(("rim", flat(sk.getPoint(g, 3)), sk.Geometry[g].Radius))
                elif kind(g) == "LineSegment":
                    sides.append(("line", (flat(sk.getPoint(g, 1)), flat(sk.getPoint(g, 2))), 0.0))
                else:
                    return None
            if [q[0] for q in sides].count("line") == 2:
                return None
            if sides[0][0] == "rim" and sides[1][0] == "line":
                sides.reverse()                          # drawn from the line, whichever was picked first
            foot = lambda q, ln: ln[0] + (ln[1] - ln[0]) * ((q - ln[0]).dot(ln[1] - ln[0]) / (ln[1] - ln[0]).dot(ln[1] - ln[0]))
            at = [q[1] if q[0] != "line" else None for q in sides]
            at = [foot(at[1 - k], sides[k][1]) if q is None else q for k, q in enumerate(at)]
            (_k, _q, r1), (_l, _m, r2) = sides
            p1, p2 = at
            u = p2 - p1
            if u.Length < 1e-9:
                p1, p2 = p1 + V(r1, 0, 0), p2 + V(r2, 0, 0)          # one centre: to the right, as it is drawn
            else:
                gap = u.Length
                u = u * (1.0 / gap)
                if gap > max(r1, r2):
                    p1, p2 = p1 + u * r1, p2 - u * r2
                elif r1 > r2:
                    p1, p2 = p1 + u * r1, p2 + u * r2                # one inside the other: the near side
                else:
                    p1, p2 = p1 - u * r1, p2 - u * r2
        else:
            p1, p2 = flat(sk.getPoint(c.First, c.FirstPos)), flat(sk.getPoint(c.Second, c.SecondPos))
        if c.Type == "DistanceX":
            p1 = V(p1.x, p2.y, 0)                        # drawn from the second point's height
        elif c.Type == "DistanceY":
            p1 = V(p2.x, p1.y, 0)
        return p1, p2

    def _corner(self, c):
        """(corner, direction in radians where the angle starts) of an angle between two lines, or None."""
        sk = self.sketch
        if c.Type != "Angle" or c.Second == -2000 or getattr(c, "Third", -2000) != -2000 or not (c.FirstPos and c.SecondPos):
            return None
        rays = []
        for g, pos in ((c.First, c.FirstPos), (c.Second, c.SecondPos)):
            if g >= 0 and type(sk.Geometry[g]).__name__ != "LineSegment":
                return None
            a, b = sk.getPoint(g, pos), sk.getPoint(g, 3 - pos) if g >= 0 else App.Vector(1, 0, 0) if g == -1 else App.Vector(0, 1, 0)
            rays.append((a, b - a))
        (a, u), (b, v) = rays
        cross = u.x * v.y - u.y * v.x
        if abs(cross) < 1e-9 * u.Length * v.Length:
            return None
        d = b - a
        return a + u * ((d.x * v.y - d.y * v.x) / cross), math.atan2(u.y, u.x)

    def _handles(self, c):
        """fix313: where the dimension's arrowheads are (sketch x, y), as FreeCAD draws them: SolidWorks'
        Instant2D changes the value only from the arrowhead handles; the text drags as text."""
        sk = self.sketch
        V = App.Vector
        if c.Type in RADIAL:
            drawn = self._drawn_radial()
            if drawn is not None:
                return drawn[0]
            ctr = sk.getPoint(c.First, 3)
            g = sk.Geometry[c.First]
            r = getattr(g, "Radius", None)
            if r is None:
                return []
            a = float(getattr(c, "LabelPosition", 0.0))
            u = V(math.cos(a), math.sin(a), 0)
            return [ctr + u * r] + ([ctr - u * r] if c.Type == "Diameter" else [])
        if c.Type == "Angle":
            corner = self._corner(c)
            if corner is None:
                return []
            at, start = corner
            r = 2.0 * float(c.LabelDistance)
            return [at + V(math.cos(a), math.sin(a), 0) * r for a in (start, start + c.Value)]
        if c.Type not in LINEAR:
            return []
        ends = self._ends(c)
        if ends is None:
            return []
        p1, p2 = ends
        d = p2 - p1
        if d.Length < 1e-12:
            return []
        d = d * (1.0 / d.Length)
        n = V(-d.y, d.x, 0) * float(getattr(c, "LabelDistance", 0.0))
        return [p1 + n, p2 + n]

    def _drawn_radial(self):
        """(arrowheads, straight) of the radius or diameter as its label draws it now, or None. straight: drawn as a
        linear dimension beside the circle; one with a foreshortened leader has the arrowhead at the rim only."""
        from .fwsketch import dimension
        node = dimension._label_node(self.index)
        if node is None or node.pnts.getNum() < 2:
            return None
        p1, p2 = (App.Vector(*tuple(node.pnts[k])[:2], 0) for k in (0, 1))
        kind = node.datumtype.getValue()
        if kind == dimension._RADIUS:
            return [p2], False
        if kind == dimension._DIAMETER:
            return [p2, p1], False
        if kind != dimension._DISTANCE or (p2 - p1).Length < 1e-9:
            return None
        way = (p2 - p1).normalize()
        across = App.Vector(-way.y, way.x, 0) * node.param1.getValue()
        return [p1 + across, p2 + across], True

    def _selected(self, widget, pos):
        """(sketch, index, constraint) of the one selected dimension when an arrowhead of it is under the pointer,
        else None: the arrowhead of a selected dimension is on top of the line or circle it points at."""
        sketch = contextbar.sketch_in_edit()
        try:
            subs = [sub.split(".")[-1] for sel in Gui.Selection.getSelectionEx() for sub in sel.SubElementNames]
            if sketch is None or len(subs) != 1 or not subs[0].startswith("Constraint"):
                return None
            index = int(subs[0][len("Constraint"):]) - 1
            c = sketch.Constraints[index]
        except (ValueError, IndexError):
            return None
        if not c.Driving or not getattr(c, "IsActive", True) or c.Type not in LINEAR + RADIAL + ("Angle",):
            return None
        self.sketch, self.index = sketch, index
        return (sketch, index, c) if self._on_handle(widget, pos, c) is not None else None

    def _direction(self, c, handle):
        """Unit vector along which the value grows when that arrowhead is dragged (away from the other one), or
        None for the ones that follow a distance from the centre or a turn."""
        if c.Type in RADIAL:
            drawn = self._drawn_radial()
            if drawn is None or not drawn[1]:
                return None
            return (drawn[0][handle] - drawn[0][1 - handle]).normalize()
        if c.Type not in LINEAR:
            return None
        if c.Type in ("DistanceX", "DistanceY"):          # signed: the second point's x minus the first's
            d = App.Vector(1, 0, 0) if c.Type == "DistanceX" else App.Vector(0, 1, 0)
            return d * (1.0 if handle else -1.0)
        p1, p2 = self._ends(c)
        d = (p2 - p1) if handle else (p1 - p2)
        return d * (1.0 / d.Length) if d.Length > 0 else None

    def _on_handle(self, widget, pos, c):
        """The number of the arrowhead under the pointer (_handles), or None."""
        try:
            tips = self._handles(c)
        except Exception as _fw_err:
            _fw_log("dimcommands.py:handles", _fw_err)
            return None
        here = self._sketch_point(widget, pos)
        away = [math.hypot(here.x - q.x, here.y - q.y) for q in tips]
        if not away or min(away) > 8.0 * self._pixel_size(widget, pos):
            return None
        return away.index(min(away))

    def _across(self, c, handle):
        """([points], [lines]) that stay while arrowhead number handle is dragged, as holdstill takes them: the
        other end of the dimension, and the direction of a line that is measured or pulled along."""
        from .fwsketch import holdstill
        lines = lambda g: g >= 0 and type(self.sketch.Geometry[g]).__name__ == "LineSegment"
        if c.Second == -2000:
            ends = [(c.First, 1), (c.First, 2)]
            keep, turn = [ends[1 - handle]], [c.First] if c.Type == "Distance" else []
        else:
            ends = [(c.First, int(c.FirstPos)), (c.Second, int(c.SecondPos))]
            (g, pos), (moved, at) = ends[1 - handle], ends[handle]
            if c.Type == "Angle" or (pos == 0 and lines(g)):
                keep = [(g, 1), (g, 2)]
            else:
                keep = [(g, pos or 3)]
            turn = [moved] if c.Type != "Angle" and at == 0 and lines(moved) else []
        return holdstill.still(self.sketch, [q for q in keep if q[0] >= 0]), turn

    # ------------------------------------------------------------------ events
    def eventFilter(self, obj, event):
        if not isinstance(event, QtCore.QEvent):
            return False     # PySide can hand a filter a stale wrapper (QLayoutItem) instead of the event
        try:
            return self._fw_filter1142(obj, event)
        except Exception as exc:
            import FreeCAD
            FreeCAD.Console.PrintWarning("FreeCAD event filter dimcommands.py: %s\n" % exc)
            return False

    def _fw_filter1142(self, obj, event):
        t = event.type()
        try:
            if t == QtCore.QEvent.MouseButtonPress and event.button() == Qt.LeftButton and self.drag is None:
                self.swallow = False
                return self._press(obj, event)
            if self.swallow and t in (QtCore.QEvent.MouseMove, QtCore.QEvent.MouseButtonRelease):
                if t == QtCore.QEvent.MouseButtonRelease or not event.buttons() & Qt.LeftButton:
                    self.swallow = False
                return True
            if t == QtCore.QEvent.MouseMove and self.drag is not None:
                self._move(obj, event)
                return True
            if t == QtCore.QEvent.MouseButtonRelease and self.drag is not None and event.button() == Qt.LeftButton:
                self._release()
                return True
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: Instant2D: %s\n" % error)
            self._drag_over()
        return False

    def _press(self, widget, event):
        shell = sketchtoolpm._shell()
        if shell is not None and contextbar.tool_running(shell):
            return False
        pos = event.pos()
        found = self._selected(widget, pos) or self._hovered()
        if found is None:
            return False
        self.sketch, index, c = found
        self.index = index
        handle = self._on_handle(widget, pos, c)
        if handle is None:
            return False        # fix313: the text (or line) drags as FreeCAD's label move, as SolidWorks
        self.drag = {"index": index, "start": c.Value, "type": c.Type, "press": pos, "moved": False,
                     "from": self._sketch_point(widget, pos), "dir": self._direction(c, handle), "last": c.Value,
                     "pixel": self._pixel_size(widget, pos), "widget": widget, "handle": handle}
        if c.Type == "Angle":
            corner = self._corner(c)[0]
            self.drag.update(start=math.degrees(c.Value), last=math.degrees(c.Value), corner=corner, turned=0.0,
                             ray=self.drag["from"] - corner)
        # Esc is the drag's while it runs, also with the dimension's page open
        from . import events
        events.register("instant2d-keys", (QtCore.QEvent.KeyPress, QtCore.QEvent.ShortcutOverride), self._keys, pre=True)
        return True

    def _keys(self, _obj, event):
        if self.drag is None or event.key() != Qt.Key_Escape:
            return False
        if event.type() == QtCore.QEvent.KeyPress:
            self._cancel()
        event.accept()
        return True

    def _drag_over(self):
        from . import events
        d, self.drag = self.drag, None
        events.unregister("instant2d-keys")
        return d

    def _unit(self):
        """One of the part's length units in mm: the steps are round numbers in it."""
        from . import dimensionpm
        return dimensionpm.unit_of({}, self.sketch.Document)[1]

    def _dragged_value(self, here, free):
        """The value for the pointer at here (mm or degrees), or None; free: no steps."""
        d = self.drag
        if d["type"] == "Angle":
            ray, old = here - d["corner"], d["ray"]
            if ray.Length < 1e-9:
                return None
            d["turned"] += math.degrees(math.atan2(old.x * ray.y - old.y * ray.x, old.dot(ray)))
            d["ray"] = ray
            value = d["start"] + d["turned"] * (1.0 if d["handle"] else -1.0)
            step = 0.01 if free else min(_nice_step(math.degrees(d["pixel"] * 8 / ray.Length)), 15.0)
            return min(max(round(value / step) * step, 0.1), 359.9)     # never through zero: the lines would fold over
        if d["type"] in RADIAL and d["dir"] is not None:       # the centre stays: each end moves half of the change
            value = d["start"] + (here - d["from"]).dot(d["dir"]) * 2
        elif d["type"] in RADIAL:
            centre = self.sketch.getPoint(self.sketch.Constraints[d["index"]].First, 3)
            grab = (d["from"] - centre).Length
            value = d["start"] + ((here - centre).Length - grab) * (2 if d["type"] == "Diameter" else 1)
        elif d["dir"] is not None:
            value = d["start"] + (here - d["from"]).dot(d["dir"]) * (-1.0 if d["type"] == "Distance" and d["start"] < 0 else 1.0)
        else:
            return None
        if not free:
            unit = self._unit()
            step = _nice_step(d["pixel"] * 8 / unit) * unit
            value = round(value / step) * step
        # never through zero: the solver would flip the geometry over
        return value if value * (d["start"] or 1.0) > 1e-9 else None

    def _set(self, value):
        """The dimension to value, with the end across from the dragged arrowhead held still."""
        from .fwsketch import modifybox
        d = self.drag
        c = self.sketch.Constraints[d["index"]]
        if d["type"] == "Angle":
            quantity = App.Units.Quantity("%.12g deg" % value)
        else:
            quantity = App.Units.Quantity("%.12g mm" % value)
        rim = d["type"] == "Distance" and any(
            pos == 0 and g >= 0 and type(self.sketch.Geometry[g]).__name__ != "LineSegment"
            for g, pos in ((c.First, c.FirstPos), (c.Second, c.SecondPos)))
        if d["type"] in RADIAL or rim:
            modifybox.set_datum(self.sketch, d["index"], quantity, d["type"])
        else:
            from .ordinatealign import keep_outside_rows
            with keep_outside_rows(self.sketch):
                modifybox.set_value(self.sketch, d["index"], quantity, hold=self._across(c, d["handle"]))

    def _move(self, widget, event):
        d = self.drag
        if not d["moved"]:
            if (event.pos() - d["press"]).manhattanLength() < QtWidgets.QApplication.startDragDistance():
                return
            from . import equations
            self.sketch.Document.openTransaction("Instant2D")
            d["back"] = equations.let_go(self.sketch, "Constraints[%d]" % d["index"])
            if d["back"] is None:
                self.sketch.Document.abortTransaction()
                self._drag_over()
                self.swallow = True     # the rest of this press is ours too
                _status(equations.HELD)
                return
            d["moved"] = True
        value = self._dragged_value(self._sketch_point(widget, event.pos()), bool(event.modifiers() & Qt.ControlModifier))
        if value is None or abs(value - d["last"]) < 1e-12:
            return
        try:
            self._set(value)
            if self.sketch.solve() != 0:
                raise ValueError("no solution")
            d["last"] = value
        except Exception:
            try:
                self._set(d["last"])
                self.sketch.solve()
            except Exception as _fw_err:
                _fw_log("dimcommands.py:1252", _fw_err)
            return
        from . import instant3d
        _status(instant3d._value_text(abs(value), App.Units.Angle if d["type"] == "Angle" else App.Units.Length,
                                      self.sketch.Document))

    def _release(self):
        d = self._drag_over()
        if not d["moved"]:
            # a plain click: select the dimension, as without Instant2D
            try:
                Gui.Selection.addSelection(self.sketch.Document.Name, self.sketch.Name,
                                           "Constraint%d" % (d["index"] + 1))
            except Exception as _fw_err:
                _fw_log("dimcommands.py:1264", _fw_err)
            return
        d["back"]()
        self.sketch.Document.commitTransaction()
        sketchtoolpm._refresh(self.sketch)
        from . import dimensionpm
        dimensionpm.show_current(self.sketch)

    def _cancel(self):
        d = self._drag_over()
        if d["moved"]:
            self.sketch.Document.abortTransaction()
            sketchtoolpm._refresh(self.sketch)
        _status("Instant2D: dimension put back.")


_instant2d = None


def instant2d():
    global _instant2d
    if _instant2d is None:
        _instant2d = Instant2D()
        _instant2d.start()
    return _instant2d


# --------------------------------------------------------------------------- commands
class _SketchCommand:
    MENU = ""
    TIP = ""
    PIXMAP = "Constraint_Lock"

    def GetResources(self):
        return {"Pixmap": self.PIXMAP, "MenuText": self.MENU, "ToolTip": self.TIP, "CmdType": "ForEdit"}

    def IsActive(self):
        return contextbar.sketch_in_edit() is not None


class FullyDefineSketchCommand(_SketchCommand):
    MENU = "Fully Define Sketch"
    TIP = "Fully defines a sketch: adds the fitting relations, then dimensions, until nothing is free"

    def Activated(self):
        sketch = contextbar.sketch_in_edit()
        if sketch is not None:
            sketchtoolpm.open_page(FullyDefinePage(sketch))


class AutoInsertDimensionCommand(_SketchCommand):
    MENU = "Auto Insert Dimension"
    TIP = "Dimensions the sketch (or the picked entities) until it is fully defined; adds no relations"
    PIXMAP = "Constraint_Length"

    def Activated(self):
        sketch = contextbar.sketch_in_edit()
        if sketch is None:
            return
        p = _params()
        picked = _picked_geometry(sketch)
        doc = sketch.Document
        doc.openTransaction("Auto Insert Dimension")
        try:
            result = dimtools.fully_define(
                sketch, relations=(), dimensions=True, entities=picked or None,
                h_scheme=p.GetString("HorizontalScheme", "Baseline"), v_scheme=p.GetString("VerticalScheme", "Baseline"),
                h_side=p.GetInt("HorizontalSide", 1), v_side=p.GetInt("VerticalSide", 1))
        except Exception as error:
            doc.abortTransaction()
            _status("Auto Insert Dimension: %s" % error)
            return
        doc.commitTransaction()
        sketchtoolpm._refresh(sketch)
        _status(dimtools.describe(result))


class ScanEqualCommand(_SketchCommand):
    MENU = "Scan Equal"
    TIP = "Finds lines of equal length and arcs or circles of equal radius, and sets them equal"
    PIXMAP = "Constraint_EqualLength"

    def Activated(self):
        sketch = contextbar.sketch_in_edit()
        if sketch is not None:
            sketchtoolpm.open_page(ScanEqualPage(sketch))


def _page_command(page_class, menu, tip, pixmap):
    class Command(_SketchCommand):
        MENU, TIP, PIXMAP = menu, tip, pixmap

        def Activated(self):
            sketch = contextbar.sketch_in_edit()
            if sketch is not None:
                sketchtoolpm.open_page(page_class(sketch))
    return Command


class DynamicMirrorCommand(_SketchCommand):
    MENU = "Dynamic Mirror Entities"
    TIP = "Mirrors what you sketch about a picked line as you go; click again to stop"
    PIXMAP = "Sketcher_Symmetry"

    def Activated(self):
        mirror = dynamic_mirror()
        if mirror.active():
            mirror.stop()
            return
        sketch = contextbar.sketch_in_edit()
        if sketch is None:
            return
        lines = [i for i in relationspm.items_of(sketch, relationspm.picked_subs(sketch))
                 if i.pos == relationspm.NONE and _is_line(sketch, i.geo)]
        if lines:
            try:
                Gui.Selection.clearSelection()
            except Exception as _fw_err:
                _fw_log("dimcommands.py:1379", _fw_err)
            mirror.start(sketch, lines[0].geo)
        else:
            sketchtoolpm.open_page(DynamicMirrorPage(sketch))


class Instant2DCommand(_SketchCommand):
    MENU = "Instant2D"
    TIP = "Drag a dimension in the sketch to change its value"
    PIXMAP = "Constraint_Length"

    def GetResources(self):
        res = super().GetResources()
        res["Checkable"] = instant2d_on()
        try:
            from . import simicons      # its own drawing, not the Length constraint's
            res["Pixmap"] = simicons.svg("Instant2D") or res.get("Pixmap")
        except Exception as _fw_err:
            _fw_log("dimcommands.py:pixmap", _fw_err)
        return res

    def IsActive(self):
        # the button's pressed look follows the setting (the action toggles itself when clicked)
        on = instant2d_on()
        try:
            actions = Gui.Command.get("SWStyle_Instant2D").getAction()
        except Exception:
            actions = []
        for action in actions:
            if action.isChecked() != on:
                blocked = action.blockSignals(True)
                action.setChecked(on)
                action.blockSignals(blocked)
        return App.ActiveDocument is not None     # SolidWorks greys it with no document open

    def Activated(self, checked=0):
        try:
            has_action = bool(Gui.Command.get("SWStyle_Instant2D").getAction())
        except Exception:
            has_action = False
        # a toolbar or menu action toggles itself and says its new state; without one
        # (Gui.runCommand), each run switches it over
        on = bool(checked) if has_action else not instant2d_on()
        _params().SetBool(INSTANT2D, on)
        instant2d().attach()
        _status("Instant2D is %s: %s" % ("on" if on else "off",
                "drag a dimension to change its value." if on else "dragging a dimension moves its text."))


COMMANDS = {
    "SWStyle_FullyDefineSketch": FullyDefineSketchCommand,
    "SWStyle_AutoInsertDimension": AutoInsertDimensionCommand,
    "SWStyle_ScanEqual": ScanEqualCommand,
    "SWStyle_BaselineDimension": _page_command(
        BaselinePage, "Baseline Dimension", "Dimensions several entities from one baseline",
        "Constraint_HorizontalDistance"),
    "SWStyle_ChainDimension": _page_command(
        ChainPage, "Chain Dimension", "Dimensions entities end to end, each from the one before",
        "Constraint_HorizontalDistance"),
    "SWStyle_OrdinateDimension": _page_command(
        OrdinatePage, "Ordinate Dimension", "Dimensions entities from a zero point",
        "Constraint_HorizontalDistance"),
    "SWStyle_HorizontalOrdinateDimension": _page_command(
        HorizontalOrdinatePage, "Horizontal Ordinate Dimension",
        "Horizontal dimensions of entities from a zero point", "Constraint_HorizontalDistance"),
    "SWStyle_AngularRunningDimension": _page_command(
        AngularRunningPage, "Angular Running Dimension", "Angles of several lines, running from one line at 0 degrees",
        "Constraint_InternalAngle"),
    "SWStyle_SymmetricLinearDiameterDimension": _page_command(
        SymmetricDiameterPage, "Symmetric Linear Diameter Dimension",
        "Full width of entities across a centerline, as on a revolve profile", "Constraint_Symmetric"),
    "SWStyle_ChamferDimension": _page_command(
        ChamferDimensionPage, "Chamfer Dimension", "Length and angle of a sketch chamfer", "Sketcher_CreateChamfer"),
    "SWStyle_DynamicMirror": DynamicMirrorCommand,
    "SWStyle_Instant2D": Instant2DCommand,
    "SWStyle_VerticalOrdinateDimension": _page_command(
        VerticalOrdinatePage, "Vertical Ordinate Dimension",
        "Vertical dimensions of entities from a zero point", "Constraint_VerticalDistance"),
}


def register():
    try:
        have = set(Gui.listCommands())
    except Exception:
        have = set()
    for name, cls in COMMANDS.items():
        if name in have:
            continue
        try:
            Gui.addCommand(name, cls())
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: %s not added: %s\n" % (name, error))
    try:
        from . import sketchxpert, polygonpm, sketchview, derivedsketch, sketchfillet, sketchpattern, sketchmove
        derivedsketch.register()
        sketchfillet.register()
        sketchpattern.register()
        sketchmove.register()
        sketchxpert.register()
        polygonpm.register()
        sketchview.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: SketchXpert, Edit Polygon, sketch view toggles: %s\n" % error)
    try:
        instant2d()     # watches the sketch view whenever Instant2D is on
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Instant2D: %s\n" % error)


register()
