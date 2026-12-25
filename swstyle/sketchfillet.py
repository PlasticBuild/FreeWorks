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
    """Sketcher/General FwFilletConstrainedCorners (on by default): Keep constrained corners keeps the corner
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
    except the Coincident that joins those ends to each other, the ones that hold a converted curve to its model edge
    (it stays On the edge), and the length of a whole line that ends there: it goes from end to end, and FreeCAD
    deletes it with the corner."""
    from . import onedge
    ends = set(_ends_at(sketch, point))
    curves = {g for g, _pos in ends}
    out, own = [], onedge.own_edge(sketch)
    for i, c in enumerate(sketch.Constraints):
        if i in own:
            continue
        names = {(c.First, int(c.FirstPos)), (c.Second, int(c.SecondPos)), (c.Third, int(c.ThirdPos))}
        mine = names & ends or _whole_length(c) and c.First in curves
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
    arc1-arc2, arc2-arc3) and puts the one radius dimension on the last. Off: every fillet Equal to the
    first, the first dimensioned. Mod/Sketcher/General FwFilletEqualChain."""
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
    from . import geomkeep
    solid = geomkeep.numbers(sketch)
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
        geomkeep.hand_on(sketch, solid)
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


SHARP = "FwFilletSharp_"        # FwFilletSharp_<fillet>_<n>: the relations between a fillet's lines and the kept corner's construction lines
OWN = "FwFilletArc_"            # FwFilletArc_<fillet>_<n>: the fillet arc's two Tangents


def sw_rows():
    """Sketcher/General FwFilletSwRows: Display/Delete Relations lists a fillet as SolidWorks (GUI read 02 G26,
    read 03 F3): its two Tangents and its Radius, and nothing for the kept corner."""
    try:
        return App.ParamGet(GENERAL).GetBool("FwFilletSwRows", False)
    except Exception:
        return False


def _fillet_of(name):
    """The number of the fillet a relation named OWN<k>_<n> belongs to, else None."""
    if not name or not name.startswith(OWN):
        return None
    return name[len(OWN):].partition("_")[0]


def fillet_arcs(constraints):
    """The arcs made by Sketch Fillet: what the two Tangents of one fillet share."""
    found = {}
    for c in constraints:
        k = _fillet_of(c.Name)
        if k is not None:
            found.setdefault(k, []).append({c.First, c.Second})
    out = set()
    for pairs in found.values():
        for a in pairs:                 # a copy of the fillet keeps the names: its own pair shares its own arc
            shared = [a & b for b in pairs if b is not a and a & b]
            out |= shared[0] if shared else a
    return out


def _name_own(sketch, arc):
    """Name the new fillet arc's two Tangents."""
    constraints = sketch.Constraints
    used = {_fillet_of(c.Name) for c in constraints}
    k = 0
    while str(k) in used:
        k += 1
    n = 0
    for i, c in enumerate(constraints):
        if c.Type == "Tangent" and arc in (c.First, c.Second) and not c.Name:
            sketch.renameConstraint(i, "%s%d_%d" % (OWN, k, n))
            n += 1


def _name_sharp(sketch, ids):
    """Name the kept corner's own relations."""
    names = [c.Name for c in sketch.Constraints]
    used = {n[len(SHARP):].partition("_")[0] for n in names if n.startswith(SHARP)}
    k = 0
    while str(k) in used:
        k += 1
    for n, i in enumerate(ids):
        if not names[i]:
            sketch.renameConstraint(i, "%s%d_%d" % (SHARP, k, n))


def _corner_tangents(sketch, geo_before, construction_before=None):
    """The Tangent relations between the new fillet arc's two lines and the construction lines
    FreeCAD keeps at the corner. Only the corner's own stubs count: geometry that was construction
    before the fillet is the user's, and its Tangent stays shown (review T1; FreeCAD moves the
    user's relation from the old line onto the new trimmed line, so it looks new)."""
    geometry = sketch.Geometry
    arcs = [g for g in range(geo_before, len(geometry)) if dimtools._kind(geometry[g]) == "arc"]
    if not arcs:
        return []
    arc = arcs[0]           # the fillet comes first; the rest of a kept corner's arc is a new arc too
    cons = sketch.Constraints
    sides = set()
    for c in cons:
        if c.Type == "Tangent" and arc in (c.First, c.Second):
            sides.add(c.Second if c.First == arc else c.First)
    sides.discard(arc)
    ids = []
    for i, c in enumerate(cons):
        # a line and its stub are held together by Tangent, an arc and its stub by two Coincidents (end and center)
        if c.Type not in ("Tangent", "Coincident") or c.First < 0 or c.Second < 0:
            continue
        pair = (c.First, c.Second)
        for a, b in (pair, pair[::-1]):
            if (a in sides and b != arc and sketch.getConstruction(b) and not sketch.getVirtualSpace(i)
                    and (construction_before is None or b not in construction_before)):
                ids.append(i)
                break
    return ids


def _hide_corner_tangents(sketch, geo_before, helpers, construction_before=None):
    """Hide (virtual space) the kept corner's own Tangents, and keep them out of the relations list."""
    ids = _corner_tangents(sketch, geo_before, construction_before)
    if ids and helpers.hide_tool_relations_on():
        sketch.setVirtualSpace(ids, True)
    if ids and sw_rows():
        _name_sharp(sketch, ids)


def _beside_equal(sketch, arc, index):
    """The radius of several fillets: FreeCAD puts its text over the middle of the arc, where the Equal symbol stands and hides it."""
    try:
        g = sketch.Geometry[arc]
        at = g.value(g.FirstParameter + 0.85 * (g.LastParameter - g.FirstParameter)) - g.Location
        sketch.setLabelPosition(index, math.atan2(at.y, at.x))
    except Exception as _fw_err:
        _fw_log("sketchfillet.py:label", _fw_err)


def _whole_length(c):
    """The length of a whole line or arc: typed while it was drawn, or made by FreeCAD's own dimension."""
    return c.Type in ("Distance", "DistanceX", "DistanceY") and c.First >= 0 and int(c.FirstPos) == 0 and c.Second == -2000


def _hold_equations(sketch):
    """[(name, equation, had a name)] of the sizes said of a whole line: its length, a distance to it, an angle. FreeCAD makes
    such a size anew, up to the kept corner, when it rounds an end of the line; it keeps the name then, but not the
    equation. One without a name gets one for now."""
    held, constraints = [], sketch.Constraints
    texts = {path.lstrip("."): text for path, text in sketch.ExpressionEngine}
    for i, c in enumerate(constraints):
        text = texts.get("Constraints[%d]" % i) or (c.Name and texts.get("Constraints." + c.Name))
        if text and (int(c.FirstPos) == 0 or c.Second > -2000 and int(c.SecondPos) == 0):
            name = c.Name or "FwFilletLength_%d" % i
            if not c.Name:
                sketch.renameConstraint(i, name)
            held.append((name, text, bool(c.Name)))
    return held


def _give_equations(sketch, held):
    if not held:
        return
    there = {path.lstrip(".") for path, _text in sketch.ExpressionEngine}
    index = {c.Name: i for i, c in enumerate(sketch.Constraints) if c.Name}
    for name, text, named in held:
        if name in index:
            if "Constraints." + name not in there and "Constraints[%d]" % index[name] not in there:
                sketch.setExpression("Constraints[%d]" % index[name], text)      # a name can have a space
            if not named:
                sketch.renameConstraint(index[name], "")


def make_fillets(sketch, corners, radius, keep_corners=True, each=False):
    """Fillets every corner (points in sketch coordinates); (arcs made, corners that failed)."""
    from . import geomkeep, onedge, touchkeep
    held, solid = _hold_equations(sketch), geomkeep.numbers(sketch)
    touching, converted = touchkeep.read(sketch), onedge.read(sketch)
    try:
        return _make_fillets(sketch, corners, radius, keep_corners, each)
    finally:
        pairs = []
        geomkeep.hand_on(sketch, solid, pairs)
        touchkeep.carry(sketch, pairs)
        touchkeep.give_back(sketch, touching)
        onedge.give_back(sketch, converted)
        _give_equations(sketch, held)


def _make_fillets(sketch, corners, radius, keep_corners, each):
    from . import onedge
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
        joined = onedge.join(sketch, *ends[0][:2], *ends[1][:2], keep)
        try:
            if any(e[2] == "arc" for e in ends):
                # FreeCAD rounds a corner with an arc only when it is told the two curves and where to touch them
                from . import filletlook
                where = filletlook.arc(sketch, [e[:2] for e in ends], float(radius))
                if where is None:
                    onedge.undo_join(sketch, joined)
                    failed += 1
                    continue
                sketch.fillet(ends[0][0], ends[1][0], where[1], where[2], float(radius), True, keep)
                filletlook.settle(sketch, geometry, [e[:2] for e in ends], before, where, keep)
            elif explicit:
                (a, pa, _), (b, pb, _) = ends
                sketch.fillet(a, b, sketch.getPoint(a, 3 - pa), sketch.getPoint(b, 3 - pb),
                              float(radius), True, keep)
            else:
                sketch.fillet(found[0], found[1], float(radius), True, keep)
        except Exception:
            onedge.undo_join(sketch, joined)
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
            arcs.append(new[0])     # the fillet comes first; the rest of a kept corner's arc is a new arc too
            if sw_rows():
                try:
                    _name_own(sketch, new[0])
                except Exception as _fw_err:
                    _fw_log("sketchfillet.py:name", _fw_err)
        else:
            failed += 1
    C = dimtools._constraint
    chain = equal_chain()       # FwFilletEqualChain: Equal to the previous fillet, as SolidWorks
    sized = len(arcs) - 1 if chain else 0       # SolidWorks dimensions the last fillet of the call
    for k, arc in enumerate(arcs):
        if k == sized or each:
            i = sketch.addConstraint([C("Radius", arc, float(radius))])[0]        # as a list: without a solve for each
            if len(arcs) > 1 and not each:
                _beside_equal(sketch, arc, i)
        else:
            sketch.addConstraint([C("Equal", arc, arcs[k + 1]) if chain else C("Equal", arcs[0], arc)])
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


class _CornerObserver(sketchtoolpm.PickObserver):
    """The picks, and what is under the pointer."""

    def setPreselection(self, *args):
        page = self.page
        if page is not None and sketchtoolpm.alive(page):
            QtCore.QTimer.singleShot(0, self._hovered)

    removePreselection = setPreselection

    def _hovered(self):
        page = self.page
        if page is not None and sketchtoolpm.alive(page):
            try:
                page.hovered()
            except Exception as _fw_err:
                _fw_log("sketchfillet.py:hovered", _fw_err)


NO_CORNER = "Select a corner where two non-construction sketch edges meet."


class SketchFilletPage(sketchtoolpm.ToolPage):
    TITLE = "Sketch Fillet"
    ICON = "SKETCH_FILLET"
    PIXMAP = "Sketcher_CreateFillet"
    LOOK_PICKED = True

    def build(self):
        p = _params()
        self.corners = []
        self._first_line = None
        self._under = None          # the corner under the pointer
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
        self.radius.valueChanged.connect(lambda *a: self._look())
        g.content.addWidget(self.radius)
        self.keep = QtWidgets.QCheckBox("Keep constrained corners", g.body)
        self.keep.setChecked(p.GetBool("KeepCorners", True))
        self.each = QtWidgets.QCheckBox("Dimension each fillet", g.body)
        self.each.setChecked(p.GetBool("DimensionEach", False))
        g.content.addWidget(self.keep)
        g.content.addWidget(self.each)
        from . import pmboxes
        pmboxes.bind(self.list, remove=self._take_out, clear=self._take_all_out)
        self.observer = _CornerObserver(self)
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
        if subs and not corners:
            self.show_note(NO_CORNER, True)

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
                self._look()
                return
            point = _corner_of_lines(self.sketch, self._first_line, item.geo)
            self._first_line = None
            self._look()
        if point is None or corner_at(self.sketch, point) is None:
            self.show_note(NO_CORNER, True)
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
        self._look()
        try:
            Gui.getMainWindow().statusBar().showMessage("Please review your selection.", 8000)
        except Exception as _fw_err:
            _fw_log("sketchfillet.py:205", _fw_err)

    def selection_changed(self):
        pass

    # the preview: yellow arcs at the corners in the list and at the one under the pointer (recorded in the engine
    # block and triple clamp videos), and the first line of a pair light blue
    entities = property(lambda self: [] if self._first_line is None else [self._first_line])

    def look_lines(self):
        from . import filletlook
        corners = list(self.corners)
        if self._under is not None and not any((self._under - c).Length < TOL for c in corners):
            corners.append(self._under)
        out = []
        for ends, _more in _corner_groups(self.sketch, corners, self.sketch.Geometry):
            if ends:
                out.append(filletlook.points(self.sketch, [e[:2] for e in ends], self.radius.value()))
        return out

    def _arcs_fit(self):
        """False when a corner with an arc has no room for the radius (too_large measures the lines)."""
        from . import filletlook
        for ends, _more in _corner_groups(self.sketch, self.corners, self.sketch.Geometry):
            if any(e[2] == "arc" for e in ends) and \
                    filletlook.arc(self.sketch, [e[:2] for e in ends], self.radius.value()) is None:
                return False
        return True

    def hovered(self):
        from .fwsketch import dragwatch
        under = dragwatch.preselected_point(self.sketch)
        point = None
        if under is not None and under[0] >= 0 and under[1] in (1, 2):
            point = self.sketch.getPoint(*under)
        elif under is None and self._first_line is not None:
            line = dragwatch.preselected_edge(self.sketch)
            if line is not None and line >= 0 and line != self._first_line \
                    and dimtools._kind(self.sketch.Geometry[line]) == "line":
                point = _corner_of_lines(self.sketch, self._first_line, line)
        if (point is None) != (self._under is None) or point is not None and (point - self._under).Length > TOL:
            self._under = point
            self._look()

    def _take_out(self, row):
        if 0 <= row < len(self.corners):
            del self.corners[row]
            self.list.takeItem(row)
            self._look()

    def _take_all_out(self):
        self.corners, self._first_line = [], None
        self.list.clear()
        self._look()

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
        if not self._arcs_fit():
            self.show_note("This radius does not fit every corner.", True)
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
            sketchtoolpm.settle(self.sketch, True)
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
