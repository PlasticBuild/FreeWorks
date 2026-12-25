# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Sketch Chamfer PropertyManager (tester SK7-07: the ribbon opened stock Fillet/Chamfer,
with no distance fields until a pick).

Chamfer Parameters show at once: Angle-distance or Distance-distance, Equal distance, Distance 1
and Direction 1 Angle (or Distance 2). Pick corners, or the two lines of a corner (the first line
picked is Direction 1). Each corner gets a chamfer line; a construction point stays where the sharp
corner was, On both lines, so the relations and dimensions to the corner survive, and the chamfer
is dimensioned from it. The check makes the chamfers (one Undo), the cross makes none.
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
from PySide import QtWidgets

from . import contextbar, dimtools, relationspm, sketchfillet, sketchtoolpm
from .sketchfillet import TOL, _CornerList, _corner_of_lines, _selected_corners, _take_sizes
from . import geomkeep

PARAMS = "User parameter:BaseApp/Preferences/Mod/FreeWorks/SketchChamfer"
COMMAND = "SWStyle_SketchChamfer"
NONE = -2000        # a relation's place that is not used


def _params():
    return App.ParamGet(PARAMS)


def _line_ends_at(sketch, point, geometry=None):
    out = []
    for g, geo in enumerate(sketch.Geometry if geometry is None else geometry):
        if dimtools._kind(geo) != "line" or sketch.getConstruction(g):
            continue
        for pos in (1, 2):
            if (sketch.getPoint(g, pos) - point).Length < TOL:
                out.append((g, pos))
    return out


def _free_name(sketch, base, names=None, start=1):
    if names is None:
        names = {c.Name for c in sketch.Constraints}
    k = start
    while "%s%d" % (base, k) in names or "%s%d_t1" % (base, k) in names:
        k += 1
    return "%s%d" % (base, k)


def _tie_equal(sketch, shown, follower):
    """fix304: Equal distance shows ONE dimension, as SolidWorks; the second distance is hidden and
    follows it (named <shown>_t1, as Offset Entities' followers; exprkeep drops it with the shown one)."""
    name = _free_name(sketch, "Chamfer")
    sketch.renameConstraint(shown, name)
    sketch.renameConstraint(follower, name + "_t1")
    sketch.setVirtualSpace(follower, True)
    sketch.setExpression(".Constraints[%d]" % follower, ".Constraints.%s" % name)


def _corner_plan(sketch, point, d1, second, angle_mode, first=None, geometry=None):
    ends = _line_ends_at(sketch, point, geometry)
    if len(ends) != 2:
        return None
    if first is not None and ends[1][0] == first:
        ends.reverse()
    (a, pa), (b, pb) = ends
    P = App.Vector(sketch.getPoint(a, pa))
    far_a = sketch.getPoint(a, 3 - pa)
    far_b = sketch.getPoint(b, 3 - pb)
    la, lb = (far_a - P).Length, (far_b - P).Length
    if la < TOL or lb < TOL:
        return None
    ua, ub = (far_a - P) * (1.0 / la), (far_b - P) * (1.0 / lb)
    if abs(ua.x * ub.y - ua.y * ub.x) < 1e-6:
        return None             # the two lines lie in line: no corner to cut, only a gap would be left
    phi = math.acos(max(-1.0, min(1.0, ua.dot(ub))))
    if angle_mode:
        theta = math.radians(second)
        k = math.sin(math.pi - theta - phi)
        if abs(k) < 1e-9 or theta <= 0 or theta + phi >= math.pi:
            return None
        d2 = d1 * math.sin(theta) / k
    else:
        d2 = second
    if not (0 < d1 < la - TOL and 0 < d2 < lb - TOL):
        return None
    ea, eb = P + ua * d1, P + ub * d2
    return a, pa, b, pb, P, ea, eb, d2


def _fits(sketch, corners, d1, second, angle_mode):
    geometry = sketch.Geometry
    used = {}
    for point, first in corners:
        plan = _corner_plan(sketch, point, d1, second, angle_mode, first, geometry)
        if plan is None:
            return False
        a, _, b, _, _, _, _, d2 = plan
        used[a] = used.get(a, 0.) + d1
        used[b] = used.get(b, 0.) + d2
    return all(distance < geometry[g].length() - TOL for g, distance in used.items())


LOSING = ("A segment being chamfered has a midpoint or equal length relation. The relation will be deleted and the "
          "geometry might move if the chamfer is created. Do you want to continue?")


def _losing(sketch, corners, d1, second, angle_mode):
    """The Midpoint and Equal relations of the lines being cut (indexes), as Sketch Fillet asks about them: kept, they
    hold the cut line at its old length and push the rest of the sketch. Not for a polygon, which keeps its full sides
    as guides."""
    import Part
    from . import polygonpm
    geometry = sketch.Geometry
    plans = [_corner_plan(sketch, p, d1, second, angle_mode, first, geometry) for p, first in corners]
    if not plans or not all(plans):
        return []
    ends = [end for a, pa, b, pb, *_ in plans for end in ((a, pa), (b, pb))]
    if any(isinstance(g, Part.Circle) for g in geometry) and polygonpm.profile_guides(sketch, geometry, ends):
        return []
    lines = {g for g, _pos in ends}
    return [i for i, c in enumerate(sketch.Constraints)
            if (c.Type == "Equal" and (c.First in lines or c.Second in lines))
            or (c.Type == "Symmetric" and c.First == c.Second and c.First in lines
                and {int(c.FirstPos), int(c.SecondPos)} == {1, 2})]


def _polygon_chamfers(sketch, corners, d1, second, angle_mode, equal):
    """Keep a regular polygon as the dimensional guide for its trimmed profile."""
    import Part
    from . import polygonpm
    geometry = sketch.Geometry
    if not any(isinstance(g, Part.Circle) for g in geometry):
        return False
    plans = [_corner_plan(sketch, p, d1, second, angle_mode, first, geometry) for p, first in corners]
    if not plans or not all(plans):
        return False
    ends = [end for a, pa, b, pb, *_ in plans for end in ((a, pa), (b, pb))]
    mapping = polygonpm.profile_guides(sketch, geometry, ends)
    if not mapping:
        return False
    source, release = mapping
    for k in release:
        sketch.delConstraint(k)
    if sketch.solve() != 0:
        raise ValueError("Resolve the polygon constraints before chamfering.")
    C = dimtools._constraint
    solid = geomkeep.numbers(sketch)
    cuts = {}
    for a, pa, b, pb, _, ea, eb, _ in plans:
        cuts[a, pa] = ea
        cuts[b, pb] = eb
    # The original Equal, Tangent and PointOnObject relations need the full
    # sides. Tie each new shortened side to the corresponding construction line.
    trimmed, constraints = {}, []
    if release:
        updated = geomkeep.read(sketch)
        for i, guide in source.items():
            if i != guide:
                old = updated[i]
                line = Part.LineSegment(cuts.get((i, 1), old.StartPoint), cuts.get((i, 2), old.EndPoint))
                updated[i] = geomkeep.like(old, line)
        sketch.Geometry = updated
    for i in sorted({g for g, _ in cuts}):
        if i != source[i]:
            trimmed[i] = i
            for pos in (1, 2):
                if (i, pos) in cuts:
                    constraints.append(C("PointOnObject", i, pos, source[i]))
            continue
        g = geometry[i]
        line = Part.LineSegment(cuts.get((i, 1), g.StartPoint), cuts.get((i, 2), g.EndPoint))
        sketch.toggleConstruction(i)
        new = trimmed[i] = sketch.addGeometry(line, False)
        for pos in (1, 2):
            if (i, pos) in cuts:
                constraints.append(C("PointOnObject", new, pos, i))
            else:
                constraints.append(C("Coincident", new, pos, i, pos))
    geomkeep.hand_on(sketch, solid)
    pairs, angles = [], []
    for a, pa, b, pb, _, ea, eb, d2 in plans:
        cham = sketch.addGeometry(Part.LineSegment(ea, eb), False)
        constraints.extend([C("Coincident", cham, 1, trimmed[a], pa),
                            C("Coincident", cham, 2, trimmed[b], pb),
                            C("Distance", source[a], pa, trimmed[a], pa, float(d1))])
        if angle_mode:
            angles.append((cham, trimmed[a]))
        else:
            constraints.append(C("Distance", source[b], pb, trimmed[b], pb, float(d2)))
            if equal:
                pairs.append((len(constraints)-2, len(constraints)-1))
    _add_dimensions(sketch, constraints, pairs, angles, second)
    if sketch.solve() != 0 or any((sketch.getPoint(trimmed[g], pos) - p).Length > TOL
                                  for (g, pos), p in cuts.items()):
        raise ValueError("The polygon could not hold the requested chamfer.")
    return True


def _add_dimensions(sketch, constraints, pairs, angles, second):
    if angles:
        # Build from the final segments. Adding each angle separately would
        # trigger two solver passes per corner before the final validation.
        geometry = sketch.Geometry
        for cham, edge in angles:
            angle = _angle_constraint(geometry, cham, edge, second)
            if angle is None:
                raise ValueError("The polygon could not retain the chamfer angle.")
            constraints.append(angle)
    base = sketch.ConstraintCount
    if pairs:
        # Assign both names before insertion so each rename need not
        # rewrite the expressions already installed for earlier corners.
        names = {c.Name for c in sketch.Constraints}
        start = 1
        for i, j in pairs:
            name = _free_name(sketch, "Chamfer", names, start)
            start = int(name[len("Chamfer"):]) + 1
            constraints[i].Name = name
            constraints[j].Name = name + "_t1"
    sketch.addConstraint(constraints)
    for i, j in pairs:
        sketch.setVirtualSpace(base + j, True)
        sketch.setExpression(".Constraints[%d]" % (base + j), ".Constraints." + constraints[i].Name)


def _line_chamfers(sketch, corners, d1, second, angle_mode, equal):
    """Trim a simple outline in one geometry update and one solver pass.

    A dimension or another relation attached to a corner needs the
    individual reattachment logic in chamfer_corner. Inspect the whole
    selection before making any change.
    """
    if len(corners) < 2 or sketch.ExpressionEngine:
        return False
    import Part
    geometry = geomkeep.read(sketch)
    if not all(isinstance(g, Part.LineSegment) for g in geometry):
        return False
    plans = [_corner_plan(sketch, p, d1, second, angle_mode, first, geometry) for p, first in corners]
    if not all(plans):
        return False
    cuts = {}
    joins = set()
    for a, pa, b, pb, _, ea, eb, _ in plans:
        if (a, pa) in cuts or (b, pb) in cuts:
            return False
        cuts[a, pa] = ea
        cuts[b, pb] = eb
        joins.add(frozenset(((a, pa), (b, pb))))
    remove = []
    for i, c in enumerate(sketch.Constraints):
        if c.Type in ("Horizontal", "Vertical") and not c.FirstPos and not c.SecondPos:
            continue
        if c.Type != "Coincident":
            return False
        pair = frozenset(((c.First, c.FirstPos), (c.Second, c.SecondPos)))
        if pair in joins:
            remove.append(i)
        elif any(ref in cuts for ref in pair):
            return False
    for g in {g for g, pos in cuts}:
        segment = geometry[g]
        shortened = Part.LineSegment(cuts.get((g, 1), segment.StartPoint), cuts.get((g, 2), segment.EndPoint))
        geometry[g] = geomkeep.like(segment, shortened)
    if remove:
        sketch.delConstraints(remove)
    sketch.Geometry = geometry
    C = dimtools._constraint
    constraints, pairs, angles = [], [], []
    for a, pa, b, pb, point, ea, eb, d2 in plans:
        sharp = sketch.addGeometry(Part.Point(point), True)
        cham = sketch.addGeometry(Part.LineSegment(ea, eb), False)
        constraints.extend([C("Coincident", cham, 1, a, pa), C("Coincident", cham, 2, b, pb),
                            C("PointOnObject", sharp, 1, a), C("PointOnObject", sharp, 1, b),
                            C("Distance", sharp, 1, a, pa, float(d1))])
        if angle_mode:
            angles.append((cham, a))
        else:
            constraints.append(C("Distance", sharp, 1, b, pb, float(d2)))
            if equal:
                pairs.append((len(constraints)-2, len(constraints)-1))
    _add_dimensions(sketch, constraints, pairs, angles, second)
    if sketch.solve() != 0 or any((sketch.getPoint(g, pos) - p).Length > TOL for (g, pos), p in cuts.items()):
        raise ValueError("Could not chamfer every selected corner. The sketch was restored.")
    return True


def chamfer_corner(sketch, point, d1, second, angle_mode, first=None, equal=False):
    """Chamfers the corner of two lines at point. second is Distance 2, or with angle_mode the
    Direction 1 angle in degrees. first: the geo of Direction 1. equal: Equal distance (one shown
    dimension). Returns the chamfer line or None."""
    import Part
    C = dimtools._constraint
    plan = _corner_plan(sketch, point, d1, second, angle_mode, first)
    if plan is None:
        return None
    a, pa, b, pb, P, ea, eb, d2 = plan
    from . import onedge
    onedge.join(sketch, a, pa, b, pb)
    # constraints on the corner: the A-B join goes, the rest move to the virtual sharp
    corner = {(a, pa), (b, pb)}
    sharp = sketch.addGeometry(Part.Point(P), True)
    constraints = sketch.Constraints
    moved, doomed, directions = False, [], []
    for i, c in enumerate(constraints):
        if c.Type in ("Group", "Text"):
            try:
                from .fwsketch import groups263
                if groups263.carry_on():
                    continue            # 26.3 Text / Group: ties whole entities, not the corner; kept as it is
            except Exception as _fw_err:
                _fw_log("sketchchamfer.py:group", _fw_err)
        g, cut = next(((g, pos) for g, pos in ((a, pa), (b, pb)) if c.First == g), (None, None))
        if g is not None and c.Type in ("Distance", "DistanceX", "DistanceY") and not c.FirstPos and c.Second == NONE:
            # The size of the whole line: it goes on to the sharp corner, as a size between the two ends does. Left on
            # the line that is cut short, it pushed the rest of the sketch away by the length of the cut.
            ends = [(sharp, 1) if end == cut else (g, end) for end in (1, 2)]
            (c.First, c.FirstPos), (c.Second, c.SecondPos) = ends
            moved = True
            continue
        if c.Type in ("Perpendicular", "Tangent") and {(c.First, c.FirstPos), (c.Second, c.SecondPos)} == corner:
            doomed.append(i)        # said of the two ends, it joined them too: only the direction is said again below
            directions.append((C(c.Type, c.First, c.Second), c.Name))
            continue
        refs = [(c.First, c.FirstPos), (c.Second, c.SecondPos), (c.Third, c.ThirdPos)]
        hits = [r for r in refs if r in corner]
        if not hits:
            continue
        if c.Type == "Coincident" and len(hits) == 2:
            doomed.append(i)
            continue
        # Rebind the existing constraint so names, formula references, driving
        # state, label position and virtual-space flags stay with the corner.
        for name, ref in zip(("First", "Second", "Third"), refs):
            if ref in corner:
                # In an angle, FirstPos and SecondPos orient the lines.
                # Cutting the opposite end of one of them must not turn
                # that line into a point. A third point is still movable.
                if c.Type == "Angle" and name in ("First", "Second"):
                    continue
                setattr(c, name, sharp)
                setattr(c, name + "Pos", 1)
                moved = True
    if moved:
        sketch.Constraints = constraints
    for i in reversed(doomed):
        sketch.delConstraint(i)
    geos = geomkeep.read(sketch)
    for g, pos, e in ((a, pa, ea), (b, pb, eb)):
        seg = geos[g]
        s, t = (e, seg.EndPoint) if pos == 1 else (seg.StartPoint, e)
        geos[g] = geomkeep.like(seg, Part.LineSegment(s, t))
    sketch.Geometry = geos
    cham = sketch.addGeometry(Part.LineSegment(ea, eb), False)
    cons = [C("Coincident", cham, 1, a, pa), C("Coincident", cham, 2, b, pb),
            C("PointOnObject", sharp, 1, a), C("PointOnObject", sharp, 1, b)]
    sketch.addConstraint(cons)
    for c, name in directions:
        i = dimtools.attempt(sketch, c)         # None: the other relations say it already
        if i is not None and name:
            sketch.renameConstraint(i, name)
    dims = [C("Distance", sharp, 1, a, pa, float(d1))]
    if not angle_mode:
        dims.append(C("Distance", sharp, 1, b, pb, float(d2)))
    # Both have the value they measure: tried together with one solve, each alone when the sketch can't take both.
    made = list(sketch.addConstraint(dims))
    if dimtools.state(sketch)[1]:
        dimtools._drop(sketch, made)
        made = []
        for d in dims:
            i = sketch.addConstraint([d])[0]
            if dimtools.state(sketch)[1]:
                sketch.setDriving(i, False)
            made.append(i)
    if equal and not angle_mode and len(made) == 2 and all(sketch.Constraints[i].Driving for i in made):
        try:
            _tie_equal(sketch, made[0], made[1])
        except Exception as _fw_err:
            _fw_log("sketchchamfer.py:equal", _fw_err)
    if angle_mode:
        _angle_dimension(sketch, cham, a, pa, second)
    return cham


def _angle_constraint(geometry, cham, a, degrees):
    """The Direction 1 angle between the chamfer and line A, as an angle between the two lines
    (FreeCAD's line-line Angle picks the pair of directions from the stored ends)."""
    C = dimtools._constraint
    ga, gc = geometry[a], geometry[cham]
    da = ga.EndPoint - ga.StartPoint
    dc = gc.EndPoint - gc.StartPoint
    want = math.radians(degrees)
    best = None
    for sa in (1, -1):
        for sc in (1, -1):
            u, v = da * sa, dc * sc
            ang = math.atan2(u.x * v.y - u.y * v.x, u.x * v.x + u.y * v.y)
            # fix267: FreeCAD measures from the first line to the second, counterclockwise; a chamfer
            # turning clockwise from line A is measured from the chamfer to A instead (it read 135
            # degrees for a 45 degree chamfer on one corner of a rectangle)
            for swap, value in ((False, ang), (True, -ang)):
                if value < 0:
                    continue
                if best is None or abs(value - want) < abs(best[0] - want):
                    best = (value, sa, sc, swap)
    if best is None:
        return
    _, sa, sc, swap = best
    # Angle(line1, pos1, line2, pos2): the directions point away from the given ends
    p1 = 1 if sa > 0 else 2
    p2 = 1 if sc > 0 else 2
    if swap:
        return C("Angle", cham, p2, a, p1, best[0])
    return C("Angle", a, p1, cham, p2, best[0])


def _angle_dimension(sketch, cham, a, pa, degrees):
    try:
        angle = _angle_constraint(sketch.Geometry, cham, a, degrees)
        if angle is None:
            return
        i = sketch.addConstraint([angle])[0]
    except Exception:
        return
    _, bad = dimtools.state(sketch)
    if bad:
        sketch.setDriving(i, False)


NO_CORNER = "That is not a corner where two sketch lines meet."


class SketchChamferPage(sketchtoolpm.ToolPage):
    TITLE = "Sketch Chamfer"
    ICON = "SKETCH_CHAMFER"
    PIXMAP = "Sketcher_CreateChamfer"

    def build(self):
        p = _params()
        self.corners = []                 # (point, first line or None)
        self._first_line = None
        g = self.group("Chamfer Parameters")
        self.angle_distance = QtWidgets.QRadioButton("Angle-distance", g.body)
        self.distance_distance = QtWidgets.QRadioButton("Distance-distance", g.body)
        (self.angle_distance if p.GetBool("AngleDistance", False) else self.distance_distance).setChecked(True)
        self.equal = QtWidgets.QCheckBox("Equal distance", g.body)
        self.equal.setChecked(p.GetBool("EqualDistance", True))
        from .filletpm import _spin
        self.d1 = self._number(g, p.GetFloat("Distance1", 10.0), "SWChamferSketchD1", "Distance 1")
        self.d2 = self._number(g, p.GetFloat("Distance2", 10.0), "SWChamferSketchD2", "Distance 2")
        self.angle = _spin(g.body, "SWChamferSketchAngle", "deg", 0.01, 179.99)
        self.angle.setDecimals(12)
        self.angle.setValue(p.GetFloat("Angle", 45.0))
        self.angle.setToolTip("Direction 1 Angle")
        for w in (self.angle_distance, self.distance_distance, self.equal):
            g.content.addWidget(w)
        self.form = form = QtWidgets.QFormLayout()
        # The tool scroll area has no horizontal scrollbar. Wrap the field
        # below its label when a narrow tree cannot fit both.
        form.setRowWrapPolicy(QtWidgets.QFormLayout.WrapLongRows)
        form.addRow("Distance 1:", self.d1)
        form.addRow("Direction 1 Angle:", self.angle)
        form.addRow("Distance 2:", self.d2)
        g.content.addLayout(form)
        g = self.group("Entities to Chamfer")
        self.list = _CornerList(g.body, self.doc)
        self.list.setObjectName("SWSelectedEntities")
        self.list.setFixedHeight(90)
        g.content.addWidget(self.list)
        hint = QtWidgets.QLabel("Pick corners, or the two lines of a corner (the first is Direction 1).", g.body)
        hint.setWordWrap(True)
        g.content.addWidget(hint)
        for w in (self.angle_distance, self.distance_distance, self.equal):
            w.toggled.connect(self._mode)
        self._mode()
        from . import pmboxes
        pmboxes.bind(self.list, remove=self._take_out, clear=self._take_all_out)
        self.observer = sketchtoolpm.PickObserver(self)
        Gui.Selection.addObserver(self.observer)
        subs = relationspm.picked_subs(self.sketch)
        corners, pending = _selected_corners(self.sketch, subs, lines_only=True)
        for point, first in corners:
            self._listed(point, first)
        if pending is not None:
            self.picked("Edge%d" % (pending + 1))
        elif subs:
            Gui.Selection.clearSelection()
            if not corners:
                self.show_note(NO_CORNER, True)

    def _number(self, g, value, name, tip):
        from .filletpm import _spin
        box = _spin(g.body, name, "mm", 0.001, 1e6)
        box.setDecimals(12)
        box.setValue(value)
        box.setToolTip(tip)
        return box

    def _mode(self, *args):
        ang = self.angle_distance.isChecked()
        self.equal.setVisible(not ang)
        self.form.setRowVisible(self.angle, ang) if hasattr(self.form, "setRowVisible") else self.angle.setVisible(ang)
        two = not ang and not self.equal.isChecked()
        if hasattr(self.form, "setRowVisible"):
            self.form.setRowVisible(self.d2, two)
        else:
            self.d2.setVisible(two)
            lab = self.form.labelForField(self.d2)
            if lab is not None:
                lab.setVisible(two)
            lab = self.form.labelForField(self.angle)
            if lab is not None:
                lab.setVisible(ang)

    def picked(self, sub):
        item = sketchtoolpm.item_of(self.sketch, sub)
        try:
            Gui.Selection.clearSelection()
        except Exception as _fw_err:
            _fw_log("sketchchamfer.py:248", _fw_err)
        if item is None or item.geo < 0:
            return
        point, first = None, None
        if item.pos in (1, 2):
            point = self.sketch.getPoint(item.geo, item.pos)
        elif item.pos == relationspm.NONE and dimtools._kind(self.sketch.Geometry[item.geo]) == "line":
            if self._first_line is None or self._first_line == item.geo:
                self._first_line = item.geo
                self.show_note("Now pick the other line of the corner.")
                return
            point = _corner_of_lines(self.sketch, self._first_line, item.geo)
            first = self._first_line
            self._first_line = None
        if point is None or len(_line_ends_at(self.sketch, point)) != 2:
            self.show_note(NO_CORNER, True)
            return
        if any((point - c[0]).Length < TOL for c in self.corners):
            return
        self._listed(point, first)

    def _listed(self, point, first):
        self.corners.append((App.Vector(point), first))
        self.list.add_point(point)
        self.show_note("")

    def selection_changed(self):
        pass

    def _take_out(self, row):
        if 0 <= row < len(self.corners):
            del self.corners[row]
            self.list.takeItem(row)

    def _take_all_out(self):
        self.corners, self._first_line = [], None
        self.list.clear()

    def values(self):
        ang = self.angle_distance.isChecked()
        d1 = self.d1.value()
        if ang:
            return d1, self.angle.value(), True
        return d1, (d1 if self.equal.isChecked() else self.d2.value()), False

    def accept(self):
        if not _take_sizes(self, self.d1, self.d2, self.angle):
            return False
        if self.corners and not _fits(self.sketch, self.corners, *self.values()):
            self.show_note("The chamfer does not fit every corner. Check the distances and angle.", True)
            return False
        return super().accept()

    def finish(self):
        if not self.corners:
            return
        d1, second, ang = self.values()
        losing = _losing(self.sketch, self.corners, d1, second, ang)
        if losing and not sketchfillet.ask_losing(LOSING):
            return
        self.begin()
        try:
            for i in reversed(losing):
                self.sketch.delConstraint(i)
            args = (self.sketch, self.corners, d1, second, ang, self.equal.isChecked())
            if not _polygon_chamfers(*args) and not _line_chamfers(*args):
                for point, first in self.corners:
                    made = chamfer_corner(self.sketch, point, d1, second, ang, first,
                                          equal=not ang and self.equal.isChecked())
                    if made is None or self.sketch.solve() != 0:
                        raise ValueError("Could not chamfer every selected corner. The sketch was restored.")
            sketchtoolpm.settle(self.sketch, True)
        except Exception as error:
            self.undo_work()
            self.show_note(str(error), True)
            return False
        p = _params()
        p.SetBool("AngleDistance", self.angle_distance.isChecked())
        p.SetBool("EqualDistance", self.equal.isChecked())
        p.SetFloat("Distance1", self.d1.value())
        p.SetFloat("Distance2", self.d2.value())
        p.SetFloat("Angle", self.angle.value())

    def closing(self):
        try:
            Gui.Selection.removeObserver(self.observer)
        except Exception as _fw_err:
            _fw_log("sketchchamfer.py:305", _fw_err)
        self.observer.page = None


class SketchChamferCommand:
    def GetResources(self):
        return {"Pixmap": "Sketcher_CreateChamfer", "MenuText": "Sketch Chamfer",
                "ToolTip": "Chamfers sketch corners: Angle-distance or Distance-distance",
                "CmdType": "ForEdit"}

    def IsActive(self):
        # sketchfirst-1126: live with a document; with no sketch open it shows the "open a sketch first" page
        return contextbar.sketch_in_edit() is not None or App.ActiveDocument is not None

    def Activated(self):
        sketch = contextbar.sketch_in_edit()
        if sketch is not None:
            sketchtoolpm.open_page(SketchChamferPage(sketch))
        else:
            from . import solidfirstlive
            solidfirstlive.sketch_first("SketchChamfer")


def register():
    try:
        if COMMAND not in Gui.listCommands():
            Gui.addCommand(COMMAND, SketchChamferCommand())
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: %s not added: %s\n" % (COMMAND, error))
