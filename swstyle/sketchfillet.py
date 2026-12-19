# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Sketch Fillet PropertyManager.

Pick corners (or the two lines of a corner) and each gets a fillet of the
Radius. As in SolidWorks the fillets share ONE radius dimension and the others
get Equal relations, unless "Dimension each fillet" is ticked; "Keep
constrained corners" (on by default) keeps a construction point where the
sharp corner was, so dimensions and relations to it survive. The check makes
the fillets (one Undo), the cross makes none.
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

import math

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtWidgets
from . import pmlength

from . import contextbar, dimtools, relationspm, sketchtoolpm

PARAMS = "User parameter:BaseApp/Preferences/Mod/FreeWorks/SketchFillet"
GENERAL = "User parameter:BaseApp/Preferences/Mod/Sketcher/General"
TOL = 1e-6


def constrained_only():
    """Sketcher/General FwFilletConstrainedCorners (off by default): Keep constrained corners keeps the corner
    point only where the corner has dimensions or relations of its own, as in SolidWorks; with it cleared, a corner
    with dimensions or relations asks before they are deleted."""
    try:
        return App.ParamGet(GENERAL).GetBool("FwFilletConstrainedCorners", False)
    except Exception:
        return False


def _ends_at(sketch, point):
    out = []
    for g, geo in enumerate(sketch.Geometry):
        if dimtools._kind(geo) not in ("line", "arc"):
            continue
        for pos in (1, 2):
            if (sketch.getPoint(g, pos) - point).Length < TOL:
                out.append((g, pos))
    return out


def corner_constraints(sketch, point):
    """Indexes of the dimensions and relations on the corner at point: any that names an end meeting there,
    except the Coincident that joins those ends to each other."""
    ends = set(_ends_at(sketch, point))
    out = []
    for i, c in enumerate(sketch.Constraints):
        names = {(c.First, int(c.FirstPos)), (c.Second, int(c.SecondPos)), (c.Third, int(c.ThirdPos))}
        mine = names & ends
        if not mine:
            continue
        if c.Type == "Coincident" and (c.First, int(c.FirstPos)) in ends and (c.Second, int(c.SecondPos)) in ends:
            continue
        out.append(i)
    return out


def _params():
    return App.ParamGet(PARAMS)


def _corner_groups(sketch, points, geometry):
    # A single endpoint scan serves every selected corner. Only compare
    # points close enough in X, then check the full distance.
    from bisect import bisect_left, bisect_right
    targets = sorted((p.x, i) for i, p in enumerate(points))
    xs = [x for x, _ in targets]
    groups = [[] for _ in targets]
    if not targets:
        return groups
    for g, geo in enumerate(geometry):
        kind = dimtools._kind(geo)
        if kind not in ("line", "arc"):
            continue
        for pos in (1, 2):
            end = sketch.getPoint(g, pos)
            x = end.x
            if x < xs[0] - TOL or x > xs[-1] + TOL:
                continue
            for k in range(bisect_left(xs, x - TOL), bisect_right(xs, x + TOL)):
                i = targets[k][1]
                if (end - points[i]).Length < TOL:
                    groups[i].append((g, pos, kind))
    return [_profile_pair(sketch, ends) for ends in groups]


def _corner_edges(sketch, point, geometry):
    return _corner_groups(sketch, [point], geometry)[0]


def _profile_pair(sketch, ends):
    visible = [e for e in ends if not sketch.getConstruction(e[0])]
    # Construction diagonals and the sharp extensions of earlier fillets
    # can meet the next corner. Prefer the two real profile edges.
    if len(visible) == 2:
        return visible, len(ends) > 2
    # Never turn construction guides into disconnected profile arcs.
    return [], False


def corner_at(sketch, point):
    ends, _ = _corner_edges(sketch, point, sketch.Geometry)
    if not ends:
        return None
    return next((e[:2] for e in ends if e[2] == "line"), ends[0][:2])


def _corner_of_lines(sketch, a, b):
    for i in (1, 2):
        for j in (1, 2):
            p = sketch.getPoint(a, i)
            if (p - sketch.getPoint(b, j)).Length < TOL:
                return p
    return None


TOO_LARGE = "The radius is too large: a line between the corners would have no length left."


def too_large(sketch, corners, radius):
    """True when the fillets at corners would leave a line with no length (two R10 fillets on a
    20 mm side). FreeCAD makes them anyway and the sketch no longer solves; SolidWorks keeps the
    sketch as it was. Only corners where two lines meet are measured."""
    used = {}
    geometry = sketch.Geometry
    corners = list(corners)
    for point, (candidates, _) in zip(corners, _corner_groups(sketch, corners, geometry)):
        ends = [e[:2] for e in candidates if e[2] == "line"]
        if len(ends) != 2:
            continue
        (a, pa), (b, pb) = ends
        da = sketch.getPoint(a, 3 - pa) - point
        db = sketch.getPoint(b, 3 - pb) - point
        if da.Length < TOL or db.Length < TOL:
            continue
        cos = max(-1.0, min(1.0, da.dot(db) / (da.Length * db.Length)))
        angle = math.acos(cos)              # the corner's angle between the two lines
        if angle < 1e-9 or abs(angle - math.pi) < 1e-9:
            continue
        cut = float(radius) / math.tan(angle / 2)   # how far the fillet eats into each line
        used[a] = used.get(a, 0.0) + cut
        used[b] = used.get(b, 0.0) + cut
    for g, cut in used.items():
        if cut >= geometry[g].length() - 1e-6:
            return True
    return False


def equal_chain():
    """SolidWorks ties each fillet of one Sketch Fillet Equal to the one before (sw-snap-02 t15: Equal
    arc1-arc2, arc2-arc3). Off by default: every fillet Equal to the first. Mod/Sketcher/General
    FwFilletEqualChain."""
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/Sketcher/General").GetBool("FwFilletEqualChain", False)
    except Exception:
        return False


def _polygon_guides(sketch, corners):
    import Part
    from . import polygonpm
    geometry = sketch.Geometry
    if not any(isinstance(g, Part.Circle) for g in geometry):
        return None
    groups = _corner_groups(sketch, corners, geometry)
    if not groups or any(len(pair) != 2 for pair, _ in groups):
        return None
    ends = [(i, pos) for pair, _ in groups for i, pos, _ in pair]
    mapping = polygonpm.profile_guides(sketch, geometry, ends)
    if mapping:
        return ends, mapping


def _guided_fillets(sketch, corners, radius, each, guides):
    # Keep the polygon relations on full-length construction sides and
    # attach the trimmed profile only after the tangent arcs are in place.
    geometry = sketch.Geometry
    import Part
    guides, (source, release) = guides
    for k in release:
        sketch.delConstraint(k)
    sides = {}
    for i in sorted(source):
        if source[i] != i:
            sides[i] = i
            continue
        sketch.toggleConstruction(i)
        sides[i] = sketch.addGeometry(Part.LineSegment(geometry[i].StartPoint, geometry[i].EndPoint), False)
    C = dimtools._constraint
    sketch.addConstraint([C("Coincident", sides[a], pa, sides[b], pb)
                          for (a, pa), (b, pb) in zip(guides[::2], guides[1::2])])
    arcs, failed = make_fillets(sketch, corners, radius, False, each)
    if not failed:
        sketch.addConstraint([C("PointOnObject", new, pos, source[i]) if (i, pos) in guides
                              else C("Coincident", new, pos, i, pos)
                              for i, new in sides.items() for pos in (1, 2)
                              if i != new or (i, pos) in guides])
    return arcs, failed


def _construction_set(sketch):
    """Geometry that is construction already (the user's own construction circles and lines)."""
    out = set()
    for g in range(len(sketch.Geometry)):
        try:
            if sketch.getConstruction(g):
                out.add(g)
        except Exception:
            pass
    return out


def _hide_corner_tangents(sketch, geo_before, helpers, construction_before=None):
    """Hide (virtual space) the Tangent relations between the new fillet arc's two lines and the
    construction lines FreeCAD keeps at the corner. Only the corner's own stubs count: geometry that
    was construction before the fillet is the user's, and its Tangent stays shown (review T1; FreeCAD
    moves the user's relation from the old line onto the new trimmed line, so it looks new)."""
    if not helpers.hide_tool_relations_on():
        return
    geometry = sketch.Geometry
    arcs = [g for g in range(geo_before, len(geometry)) if dimtools._kind(geometry[g]) == "arc"]
    if not arcs:
        return
    arc = arcs[-1]
    cons = sketch.Constraints
    sides = set()
    for c in cons:
        if c.Type == "Tangent" and arc in (c.First, c.Second):
            sides.add(c.Second if c.First == arc else c.First)
    sides.discard(arc)
    ids = []
    for i, c in enumerate(cons):
        if c.Type != "Tangent" or c.First < 0 or c.Second < 0:
            continue
        pair = (c.First, c.Second)
        for a, b in (pair, pair[::-1]):
            if (a in sides and b != arc and sketch.getConstruction(b) and not sketch.getVirtualSpace(i)
                    and (construction_before is None or b not in construction_before)):
                ids.append(i)
                break
    if ids:
        sketch.setVirtualSpace(ids, True)


def make_fillets(sketch, corners, radius, keep_corners=True, each=False):
    """Fillets every corner (points in sketch coordinates); (arcs made, corners that failed)."""
    arcs, failed = [], 0
    for point in corners:
        geometry = sketch.Geometry
        ends, explicit = _corner_edges(sketch, point, geometry)
        if not ends:
            failed += 1
            continue
        found = next((e for e in ends if e[2] == "line"), ends[0])
        before = len(geometry)
        construction_before = _construction_set(sketch)
        keep = bool(keep_corners)
        if keep and constrained_only() and not corner_constraints(sketch, point):
            keep = False            # nothing holds the corner: no point is left there (SolidWorks)
        try:
            if explicit:
                (a, pa, _), (b, pb, _) = ends
                sketch.fillet(a, b, sketch.getPoint(a, 3 - pa), sketch.getPoint(b, 3 - pb),
                              float(radius), True, keep)
            else:
                sketch.fillet(found[0], found[1], float(radius), True, keep)
        except Exception:
            failed += 1
            continue
        geometry = sketch.Geometry
        if keep:
            # the kept corner's short construction lines are held to the fillet's lines by Tangent
            # relations; SolidWorks draws only the arc's two Tangent glyphs (read 02 F1)
            try:
                from .fwsketch import helpers as _helpers
                _hide_corner_tangents(sketch, before, _helpers, construction_before)
            except Exception as _fw_err:
                _fw_log("sketchfillet.py:hide corner tangents", _fw_err)
        new = [g for g in range(before, len(geometry)) if dimtools._kind(geometry[g]) == "arc"]
        if new:
            arcs.append(new[-1])
        else:
            failed += 1
    C = dimtools._constraint
    chain = equal_chain()       # FwFilletEqualChain: Equal to the previous fillet, as SolidWorks
    for k, arc in enumerate(arcs):
        if k == 0 or each:
            sketch.addConstraint(C("Radius", arc, float(radius)))
        else:
            sketch.addConstraint(C("Equal", arcs[k - 1] if chain else arcs[0], arc))
    sketch.solve()
    return arcs, failed


LOSING = ("A segment being filleted has a midpoint or equal length or equiDistant relation. EquiDistant "
          "relation will be deleted and the geometry might move if the fillet is created. Do you want to continue?")
CORNERS = ("A corner being filleted has dimensions or relations. They will be deleted if the fillet is created. "
           "Do you want to continue?")
ASK = []        # tests: a callable answering the question (True: Yes)


def ask_losing(text=LOSING):
    for hook in ASK:
        return bool(hook(text))
    box = QtWidgets.QMessageBox(QtWidgets.QMessageBox.Warning, "FreeCAD", text,
                                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No, Gui.getMainWindow())
    return box.exec() == QtWidgets.QMessageBox.Yes


def _selected_corners(sketch, subs, lines_only=False):
    """Match picked profile edges at shared endpoints, preserving Direction 1."""
    if not subs:
        return [], None
    geometry = sketch.Geometry
    curves, vertices = {}, []
    kinds = ("line",) if lines_only else ("line", "arc")
    for item in relationspm.items_of(sketch, subs, geometry=geometry, edge_names=False):
        if item.geo < 0:
            continue
        if item.pos in (1, 2):
            vertices.append(sketch.getPoint(item.geo, item.pos))
        elif item.pos == relationspm.NONE and not sketch.getConstruction(item.geo) and \
                dimtools._kind(geometry[item.geo]) in kinds:
            curves.setdefault(item.geo, len(curves))
    points = vertices + [sketch.getPoint(g, pos) for g in curves for pos in (1, 2)]
    matches = {}
    for k, (pair, _) in enumerate(_corner_groups(sketch, points, geometry)):
        if len(pair) != 2 or any(kind not in kinds for _, _, kind in pair):
            continue
        a, b = pair[0][0], pair[1][0]
        if a == b:
            continue
        key = tuple(sorted((g, pos) for g, pos, _ in pair))
        if k < len(vertices):
            matches.setdefault(key, ((-1, k), points[k], None))
        elif a in curves and b in curves:
            if curves[a] > curves[b]:
                a, b = b, a
            matches.setdefault(key, ((curves[a], curves[b]), points[k], a))
    ordered = sorted(matches.values(), key=lambda match: match[0])
    pending = next(iter(curves)) if len(curves) == 1 else None
    return [(point, first) for _, point, first in ordered], pending


class _CornerList(QtWidgets.QListWidget):
    """Keep original sketch coordinates when the part's units change."""

    def __init__(self, parent, doc):
        super().__init__(parent)
        self._doc = doc
        self._display = None
        self.setProperty(pmlength.KEEP, True)
        pmlength.watch_view_editor(self)

    def _refresh_document_units(self, active=None, display=None, precision=None):
        unit = display if active is self._doc and display else pmlength.unit(self._doc)
        settings = (unit, pmlength._places(self._doc, "length", precision))
        if self._display == settings:
            return
        self._display = settings
        for i in range(self.count()):
            self._describe(self.item(i))

    def _describe(self, item):
        (symbol, scale), digits = self._display
        x, y, label = item.data(QtCore.Qt.UserRole)
        values = [pmlength._shown(v / scale, digits, converted=True) + symbol for v in (x,y)]
        corner = "Corner at (%s, %s)" % tuple(values)
        item.setText(label or corner)
        item.setToolTip(corner)

    def add_point(self, point, label=""):
        self._refresh_document_units()
        item = QtWidgets.QListWidgetItem()
        item.setData(QtCore.Qt.UserRole, [point.x, point.y, label])
        self._describe(item)
        self.addItem(item)


def _take_sizes(page, *boxes):
    # The check has NoFocus and can arrive without a focus-out event.
    # With arithmetic enabled the line editor has no native validator.
    for box in boxes:
        if box.isHidden() or not box.isEnabled():
            continue
        if not box._valid_entry():
            from . import pmvalues
            reason = pmvalues._range_text(box, box.parse(box.text())) or box._invalid_example
            page.show_note(reason, True)
            box.setFocus()
            box.selectAll()
            return False
        if box._typed_size or box.lineEdit().isModified():
            box.interpretText()
    page.show_note("")
    return True


class SketchFilletPage(sketchtoolpm.ToolPage):
    TITLE = "Sketch Fillet"
    ICON = "SKETCH_FILLET"
    PIXMAP = "Sketcher_CreateFillet"

    def build(self):
        p = _params()
        self.corners = []
        self._first_line = None
        g = self.group("Entities to Fillet")
        self.list = _CornerList(g.body, self.doc)
        self.list.setObjectName("SWSelectedEntities")
        self.list.setFixedHeight(90)
        g.content.addWidget(self.list)
        hint = QtWidgets.QLabel("Pick corners, or the two lines of a corner.", g.body)
        hint.setWordWrap(True)
        g.content.addWidget(hint)
        g = self.group("Fillet Parameters")
        from .filletpm import _spin
        self.radius = _spin(g.body, "SWSketchFilletRadius", "mm", 0.001, 1e6)
        self.radius.setDecimals(12)
        self.radius.setValue(p.GetFloat("Radius", 10.0))
        self.radius.setToolTip("Fillet radius")
        g.content.addWidget(self.radius)
        self.keep = QtWidgets.QCheckBox("Keep constrained corners", g.body)
        self.keep.setChecked(p.GetBool("KeepCorners", True))
        self.each = QtWidgets.QCheckBox("Dimension each fillet", g.body)
        self.each.setChecked(p.GetBool("DimensionEach", False))
        g.content.addWidget(self.keep)
        g.content.addWidget(self.each)
        self.observer = sketchtoolpm.PickObserver(self)
        Gui.Selection.addObserver(self.observer)
        self._preselected(relationspm.picked_subs(self.sketch))

    def _preselected(self, subs):
        """Entities picked before the tool: every corner where two of the picked lines or arcs
        meet (a just-drawn rectangle, still picked, gets all four), and any picked vertex."""
        corners, pending = _selected_corners(self.sketch, subs)
        for point, _ in corners:
            self.corners.append(point)
            self._listed(point)
        if pending is not None:
            self.picked("Edge%d" % (pending + 1))
            return
        try:
            Gui.Selection.clearSelection()
        except Exception as _fw_err:
            _fw_log("sketchfillet.py:167", _fw_err)

    def picked(self, sub):
        item = sketchtoolpm.item_of(self.sketch, sub)
        try:
            Gui.Selection.clearSelection()
        except Exception as _fw_err:
            _fw_log("sketchfillet.py:174", _fw_err)
        if item is None or item.geo < 0:
            return
        point = None
        if item.pos in (1, 2):
            point = self.sketch.getPoint(item.geo, item.pos)
        elif item.pos == relationspm.NONE and dimtools._kind(self.sketch.Geometry[item.geo]) == "line":
            if self._first_line is None or self._first_line == item.geo:
                self._first_line = item.geo
                self.show_note("Now pick the other line of the corner.")
                return
            point = _corner_of_lines(self.sketch, self._first_line, item.geo)
            self._first_line = None
        if point is None or corner_at(self.sketch, point) is None:
            self.show_note("Select a corner where two non-construction sketch edges meet.", True)
            return
        if any((point - c).Length < TOL for c in self.corners):
            return
        self.corners.append(point)
        self._listed(point)
        self.show_note("")

    def _listed(self, point):
        """SolidWorks lists each corner as the fillet it will be (Fillet<1>, Fillet<2>...) and asks
        for a look at them in the status bar."""
        self.list.add_point(point, "Fillet<%d>" % (self.list.count() + 1))
        try:
            Gui.getMainWindow().statusBar().showMessage("Please review your selection.", 8000)
        except Exception as _fw_err:
            _fw_log("sketchfillet.py:205", _fw_err)

    def selection_changed(self):
        pass

    def _losing(self):
        """Relations SolidWorks warns about: a Midpoint on, or an Equal of, a line being filleted
        (indexes)."""
        groups = _corner_groups(self.sketch, self.corners, self.sketch.Geometry)
        lines = {g for ends, _ in groups for g, pos, kind in ends if kind == "line"}
        out = []
        for i, c in enumerate(self.sketch.Constraints):
            if c.Type == "Equal" and (c.First in lines or c.Second in lines):
                out.append(i)
            elif c.Type == "Symmetric" and c.First == c.Second and c.First in lines \
                    and {int(c.FirstPos), int(c.SecondPos)} == {1, 2}:
                out.append(i)       # a point on the line's midpoint
        return out

    def accept(self):
        # a radius that would leave a line with no length: the page stays open with the reason,
        # nothing is made, so a smaller radius can be typed
        if not _take_sizes(self, self.radius):
            return False
        if self.corners and too_large(self.sketch, self.corners, self.radius.value()):
            self.show_note(TOO_LARGE, True)
            return
        super().accept()

    def finish(self):
        if not self.corners:
            return
        guides = _polygon_guides(self.sketch, self.corners) if self.keep.isChecked() else None
        losing = [] if guides else self._losing()
        if losing and not ask_losing():
            return
        if constrained_only() and not self.keep.isChecked() and \
                any(corner_constraints(self.sketch, c) for c in self.corners) and not ask_losing(CORNERS):
            return
        if losing:
            self.begin()
            for i in sorted(losing, reverse=True):
                self.sketch.delConstraint(i)
        self.begin()
        try:
            if guides:
                arcs, failed = _guided_fillets(self.sketch, self.corners, self.radius.value(),
                                               self.each.isChecked(), guides)
            else:
                arcs, failed = make_fillets(self.sketch, self.corners, self.radius.value(), self.keep.isChecked(),
                                            self.each.isChecked())
            if failed or len(arcs) != len(self.corners) or self.sketch.solve() != 0:
                raise ValueError("Could not round all selected corners. The sketch was restored.")
            sketchtoolpm._refresh(self.sketch)
        except Exception as error:
            self.undo_work()
            self.show_note(str(error), True)
            return False
        p = _params()
        p.SetFloat("Radius", self.radius.value())
        p.SetBool("KeepCorners", self.keep.isChecked())
        p.SetBool("DimensionEach", self.each.isChecked())

    def closing(self):
        try:
            Gui.Selection.removeObserver(self.observer)
        except Exception as _fw_err:
            _fw_log("sketchfillet.py:256", _fw_err)
        self.observer.page = None


class SketchFilletCommand:
    def GetResources(self):
        return {"Pixmap": "Sketcher_CreateFillet", "MenuText": "Sketch Fillet",
                "ToolTip": "Rounds sketch corners: one radius dimension, Equal on the other fillets",
                "CmdType": "ForEdit"}

    def IsActive(self):
        return contextbar.sketch_in_edit() is not None

    def Activated(self):
        sketch = contextbar.sketch_in_edit()
        if sketch is not None:
            sketchtoolpm.open_page(SketchFilletPage(sketch))


COMMAND = "SWStyle_SketchFillet"


def register():
    try:
        if COMMAND not in Gui.listCommands():
            Gui.addCommand(COMMAND, SketchFilletCommand())
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: %s not added: %s\n" % (COMMAND, error))
