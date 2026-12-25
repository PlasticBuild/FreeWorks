# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' five rectangle types on stock FreeCAD (DrawSketchHandlerRectangle.h, Diagonal,
CenterAndCorner and ThreePoints methods, with package 29's centre).

Corner: click (or press) one corner, click (or release) the opposite one. Four lines joined at
the corners, two Horizontal and two Vertical, width and height read out while drawing.
Center: click the centre, then a corner.
3 Point Corner: two corners (the first side, at any angle), then the width.
3 Point Center: the centre, the middle of a side (the angle and half the width), then a corner.
Parallelogram: two corners, then the third (sides Parallel two by two).

SolidWorks' "Add construction lines" (the Rectangle PropertyManager): From Corners (the
diagonals) or From Midpoints (lines joining the middles of opposite sides). On by default for the
two centre types, off for the others; the centre types put a centre point at the Midpoint of a
construction line. Start values: Mod/Sketcher/General RectangleConstructionLines (Corner, 3 Point
Corner, Parallelogram), RectangleConstructionLinesCenter (the centre types; CenterRectangleDiagonals
off, the Options box, turns it off too), RectangleConstructionLinesFrom. The page sets the running
tool's add_lines / lines_from / construction at once. The first and last click get their
automatic relations."""

import math

import FreeCAD as App
import Part
import Sketcher

from .vec import add, sub, mul, dot, unit, perp, length
from . import inference as I
from . import geom
from .snap import FORCED, shift_held
from .toolbase import SketchTool, fmt_length, fmt_angle, edited_sketch, GENERAL_GROUP, param_bool, toward, side_of, lines_of

CORNER, CENTER = "corner", "center"
THREE_CORNER, THREE_CENTER, PARALLELOGRAM = "three_corner", "three_center", "parallelogram"
TITLES = {CORNER: "Corner Rectangle", CENTER: "Center Rectangle", THREE_CORNER: "3 Point Corner Rectangle",
          THREE_CENTER: "3 Point Center Rectangle", PARALLELOGRAM: "Parallelogram"}
FROM_CORNERS, FROM_MIDPOINTS = "From Corners", "From Midpoints"
CENTERED = (CENTER, THREE_CENTER)


def three_point_sw_relations():
    """rect3pt r1: Mod/Sketcher/General FwThreePointRectRelationsSW (default on): 3 Point Corner/Center Rectangle
    relations as SolidWorks adds them (one Parallel pair, Perpendicular at both corners of the first side)."""
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/Sketcher/General").GetBool(
            "FwThreePointRectRelationsSW", True)
    except Exception:
        return True
THREE_CLICKS = (THREE_CORNER, THREE_CENTER, PARALLELOGRAM)


BARE_GROUP = "User parameter:BaseApp/Preferences/Mod/Sketcher/Snap"
BARE_OPTION = "FwAutoOffBareRectangle"


def bare_rectangle():
    """SolidWorks: with Tools > Sketch Settings > Automatic Relations off, a rectangle (every kind)
    is placed with no Horizontal, Vertical, Parallel, Perpendicular or Equal of its own (SW read
    sw-snap-01b s09 auto_off: 0 relations). The corners still join. Option off by default: the
    stock tool keeps its sides' relations."""
    try:
        if not App.ParamGet(BARE_GROUP).GetBool(BARE_OPTION, False):
            return False
        from .toolbase import automatic_relations
        return not automatic_relations()
    except Exception:
        return False


def diagonals():
    """SolidWorks' "Add construction lines" for the Center Rectangle (relations stock-06)."""
    return param_bool(GENERAL_GROUP, "CenterRectangleDiagonals", True)


def centre_on_diagonals():
    """SolidWorks: the Center Rectangle's centre point is Coincident with each construction diagonal
    (sw-snap-02 t12 auto_on: two Coincident rows, Pt to each diagonal; no Midpoint). Off by default:
    the centre stays at the Midpoint of the first diagonal (package 29). Mod/Sketcher/General
    FwCenterRectOnDiagonals."""
    return param_bool(GENERAL_GROUP, "FwCenterRectOnDiagonals", False)


def start_lines(method):
    """(add construction lines, From Corners / From Midpoints) a new tool starts with."""
    from .. import nativepms
    prefs = nativepms._params()
    center = method in CENTERED
    flag = "RectangleConstructionLines" + ("Center" if center else "")
    # Older pages stored only SketchTools. Respect any explicit sketch
    # setting and use the previous page choice on an untouched profile.
    on = param_bool(GENERAL_GROUP, flag, prefs.GetBool(flag, center))
    if center and not diagonals():
        on = False
    key = "RectangleConstructionLinesFrom"
    frm = App.ParamGet(GENERAL_GROUP).GetString(key, prefs.GetString(key, FROM_CORNERS))
    return on, (frm if frm in (FROM_CORNERS, FROM_MIDPOINTS) else FROM_CORNERS)


def _cross(a, b):
    return a[0] * b[1] - a[1] * b[0]


class RectangleTool(SketchTool):
    def __init__(self, gdoc, sketch, method=CORNER):
        super().__init__(gdoc, sketch)
        self.method = method
        self.add_lines, self.lines_from = start_lines(method)
        self.reset()

    def icon_name(self):
        return "Sketcher_Pointer_Create_Box_Center" if self.method in CENTERED else "Sketcher_Pointer_Create_Box"

    def title(self):
        return TITLES.get(self.method, "Corner Rectangle")

    def reset(self):
        super().reset()
        self.anchor = None      # corner1 or the centre
        self.second = None      # the second click of the three-click types
        self.corners = None     # the four corners while the rectangle is placed (the page's Parameters)
        self.center = None
        self.last_pos = None
        self.sug = [[], [], []]

    # --- the four corners for the pointer -------------------------------------------------------
    def _corners(self, pos):
        a, b = self.anchor, self.second
        if self.method == CENTER:
            return geom.rectangle_corners(sub(a, sub(pos, a)), pos)[0]
        if self.method == CORNER:
            return geom.rectangle_corners(a, pos)[0]
        if self.method == THREE_CORNER:
            n = perp(unit(sub(b, a)))
            h = mul(n, dot(sub(pos, b), n))
            return (a, b, add(b, h), add(a, h))
        if self.method == THREE_CENTER:
            u = sub(b, a)                       # centre to the middle of a side
            v = perp(unit(u))
            t = mul(v, dot(sub(pos, b), v))
            return (sub(add(a, u), t), add(add(a, u), t), add(sub(a, u), t), sub(sub(a, u), t))
        return (a, b, pos, add(a, sub(pos, b)))      # parallelogram

    def _square_pos(self, pos):
        """The pointer moved so that the rectangle is a square."""
        a, b = self.anchor, self.second
        if self.method in (CORNER, CENTER):
            dx, dy = pos[0] - a[0], pos[1] - a[1]
            side = max(abs(dx), abs(dy))
            return (a[0] + (side if dx >= 0 else -side), a[1] + (side if dy >= 0 else -side))
        if self.method == THREE_CORNER:
            n = perp(unit(sub(b, a)))
            k = dot(sub(pos, b), n)
            return add(b, mul(n, length(sub(b, a)) * (1.0 if k >= 0 else -1.0)))
        if self.method == THREE_CENTER:
            u = sub(b, a)                       # half the side through the middle picked
            v = perp(unit(u))
            k = dot(sub(pos, b), v)
            return add(b, mul(v, length(u) * (1.0 if k >= 0 else -1.0)))
        if self.method == PARALLELOGRAM:
            # SolidWorks 2025 SP2: the second side as long as the first, at the angle the pointer gives
            d = sub(pos, b)
            if length(d) < 1e-12:
                return pos
            return add(b, mul(unit(d), length(sub(b, a))))
        return pos

    def _lines(self, c):
        """The construction lines for corners c (pairs of points)."""
        if not self.add_lines:
            return []
        if self.lines_from == FROM_MIDPOINTS:
            m = [mul(add(c[i], c[(i + 1) % 4]), 0.5) for i in range(4)]
            return [[m[0], m[2]], [m[1], m[3]]]
        return [[c[0], c[2]], [c[1], c[3]]]

    def on_move(self, p, px):
        if self.state == self.FIRST:
            self.snapper.set_reference(None)
            d = self.snap(p, px)
            self.preview([])
            self.readout(d.position, "")
            self.sug[0] = self.seek(d.position, (0.0, 0.0))
            self.corners = self.center = None
            return self.sug[0]
        three = self.method in THREE_CLICKS
        if three and self.state == self.SECOND:
            # the first side (3 Point Center: the centre to the middle of a side), at any angle
            self.snapper.set_reference(self.anchor)
            d = self.snap(p, px)
            pos = d.position
            if self.method == THREE_CENTER:
                end = sub(self.anchor, sub(pos, self.anchor))
                self.preview([], construction=[[end, pos]], points=[self.anchor])
                self.readout(pos, "L = %s" % fmt_length(2.0 * length(sub(pos, self.anchor))))
            elif self.method == THREE_CORNER:
                # SolidWorks: the first side's length and angle, "d = 139.65, a = 113.75°"
                self.preview([[self.anchor, pos]])
                rel = sub(pos, self.anchor)
                angle = math.degrees(math.atan2(rel[1], rel[0])) % 360.0
                self.readout(pos, "d = %s, a = %s" % (fmt_length(length(rel)), fmt_angle(angle)))
            else:
                self.preview([[self.anchor, pos]])
                self.readout(pos, "L = %s" % fmt_length(length(sub(pos, self.anchor))))
            self.sug[1] = self.seek(pos, sub(pos, self.anchor))
            self.corners = self.center = None
            # the pointer shows only a relation that will be made (_write): the middle of a side takes none
            return self.sug[1] if self.method != THREE_CENTER else []
        self.snapper.set_reference(self.second if three else self.anchor)
        d = self.snap(p, px, allow_angle=self.method == PARALLELOGRAM)
        pos = d.position
        # SolidWorks 2025 SP2: Shift held while the rectangle is sized makes it a square (an
        # Equal relation on two sides); the Parallelogram gets equal sides at its own angle
        # Explicit dimensions win over the Shift preview. Otherwise the
        # Equal relation and two different lengths conflict in Sketcher.
        self.square = getattr(self, "_typed_square", False) if FORCED[0] else shift_held()
        if self.square:
            pos = self._square_pos(pos)
        self.last_pos = pos
        c = self._corners(pos)
        self.corners = c
        self.center = mul(add(c[0], c[2]), 0.5)
        self.preview([[c[0], c[1], c[2], c[3], c[0]]], construction=self._lines(c),
                     points=[self.center] if self.method in CENTERED else [])
        w, h = length(sub(c[1], c[0])), length(sub(c[2], c[1]))
        if self.method in (CORNER, CENTER):
            # width and height, as SolidWorks shows them while a rectangle is drawn
            self.readout(pos, "x = %s, y = %s" % (fmt_length(w), fmt_length(h)))
        else:
            from .scene import sw_readouts
            if self.method == THREE_CORNER and sw_readouts():
                # SolidWorks shows the width being set: "d = 0.8" (FINDINGS, shot 39)
                self.readout(pos, "d = %s" % fmt_length(h))
            else:
                self.readout(pos, "%s x %s" % (fmt_length(w), fmt_length(h)))
        slot = 2 if three else 1
        self.sug[slot] = self.seek(pos, (0.0, 0.0))
        if three and not self._corner_at(c, pos):
            return []       # this click gives the width only: no relation, and no symbol that promises one
        return self.sug[slot]

    @staticmethod
    def _corner_at(c, pos):
        """The corners of c that are at pos."""
        return [i for i in range(4) if length(sub(c[i], pos)) < 1e-7]

    # --- on-screen numeric input (fix65) ---------------------------------------------------------
    def numeric_spec(self):
        cur = self.decision.position
        a, b = self.anchor, self.second
        if self.state == self.SECOND and self.method in (CORNER, CENTER):
            k = 0.5 if self.method == CENTER else 1.0
            sx, sy = side_of(cur[0] - a[0]), side_of(cur[1] - a[1])

            def place(v):
                w = v[0] * k if v[0] is not None else abs(cur[0] - a[0])
                h = v[1] * k if v[1] is not None else abs(cur[1] - a[1])
                return (a[0] + sx * w, a[1] + sy * h)
            return ("Width", "Height"), place, ("width", "height")
        if self.state == self.SECOND and self.method in THREE_CLICKS:
            k = 0.5 if self.method == THREE_CENTER else 1.0
            return ("Length",), lambda v: toward(a, cur, v[0] * k) if v[0] else None, ("length",)
        if self.state == self.THIRD and self.method in THREE_CLICKS:
            if self.method == PARALLELOGRAM:
                return ("Width",), lambda v: toward(b, cur, v[0]) if v[0] else None, ("width",)
            ref = b
            n = perp(unit(sub(b, a)))
            side = side_of(dot(sub(cur, ref), n))
            k = 0.5 if self.method == THREE_CENTER else 1.0
            return ("Width",), lambda v: add(ref, mul(n, side * v[0] * k)) if v[0] else None, ("width",)
        return None

    @staticmethod
    def _valid_corners(c):
        first, second = sub(c[1], c[0]), sub(c[2], c[1])
        return (length(first) >= 1.e-9 and length(second) >= 1.e-9
                and abs(_cross(first, second)) >= 1.e-9)

    def _typed_values(self, place, values, keys=None):
        # A blank side or the slope of a parallelogram comes from the
        # pointer. Sample it again on each Enter, including after a retry.
        from .toolbase import _retry_input
        if self.decision is None:
            _retry_input(self.numeric.edits[0], "Point in the sketch, then press Enter.")
            return
        square = len(values) == 2 and None in values and shift_held()
        if self.method not in THREE_CLICKS or self.state == self.THIRD:
            place = self.numeric_spec()[1]
            # One number plus Shift gives a square of that size. Use only
            # one driving distance together with the Equal relation.
            if square:
                side = next(v for v in values if v is not None)
                pos = place((side, side))
            else:
                pos = place(values)
            no_direction = (self.method == PARALLELOGRAM
                            and length(sub(self.decision.position, self.second)) < 1.e-9)
            if no_direction or pos is None or not self._valid_corners(self._corners(pos)):
                if None in values:
                    field = self.numeric.edits[values.index(None)]
                    note = "Enter the other size or move the pointer, then press Enter."
                else:
                    field = self.numeric.edits[0]
                    note = "Point away from the first side, then press Enter."
                _retry_input(field, note)
                return
            place = lambda _values: pos
        self._typed_square = square
        try:
            super()._typed_values(place, values, keys)
        finally:
            self._typed_square = False

    def typed_dimensions(self, geos, typed):
        lines = lines_of(self.sketch, geos)[:4]
        if len(lines) < 4:
            return []
        out = []
        if self.method in (CORNER, CENTER):
            for key, flat in (("width", True), ("height", False)):
                g = next((g for g, h in lines if h == flat), None)
                if key in typed and g is not None:
                    out.append(Sketcher.Constraint("Distance", g, typed[key]))
            return out
        first, second = lines[0][0], lines[1][0]
        if self.method == THREE_CENTER:
            first, second = second, first      # the first line is the side through the middle picked
        if "length" in typed:
            out.append(Sketcher.Constraint("Distance", first, typed["length"]))
        if "width" in typed:
            out.append(Sketcher.Constraint("Distance", second, typed["width"]))
        return out

    def on_click(self, d):
        if self.state == self.FIRST:
            self.anchor = d.position
            self.state = self.SECOND
            self.snapper.set_reference(self.anchor)
            return
        if self.method in THREE_CLICKS and self.state == self.SECOND:
            if length(sub(d.position, self.anchor)) < 1e-9:
                return
            self.second = d.position
            self.state = self.THIRD
            self.snapper.set_reference(self.second)
            return
        if self.corners is None:
            return
        if self._valid_corners(self.corners):
            self._write(self.corners)

    def _write(self, c):
        sug0, sug1, sug2 = list(self.sug[0]), list(self.sug[1]), list(self.sug[2])
        sk = self.sketch
        method = self.method
        lines = self._lines(c)
        frm = self.lines_from
        center = self.center if method in CENTERED and lines else None
        last = self.last_pos
        square = getattr(self, "square", False)

        def line(a, b, construction=None):
            return self.add_geometry(Part.LineSegment(App.Vector(a[0], a[1], 0), App.Vector(b[0], b[1], 0)),
                                     construction)

        def body():
            first = line(c[0], c[1])
            line(c[1], c[2])
            line(c[2], c[3])
            line(c[3], c[0])
            cs = []         # one add for all: each add solves and redraws the whole sketch (review 1119 perf2)
            for i in range(4):
                cs.append(Sketcher.Constraint("Coincident", first + i, I.END, first + (i + 1) % 4, I.START))
            if bare_rectangle():
                pass        # Automatic relations off: the sides stay free (FwAutoOffBareRectangle)
            elif method in (CORNER, CENTER):
                type_a, type_b = geom.rectangle_relation_types(c[0], c[2])
                cs.append(Sketcher.Constraint(type_a, first))
                cs.append(Sketcher.Constraint(type_a, first + 2))
                cs.append(Sketcher.Constraint(type_b, first + 1))
                cs.append(Sketcher.Constraint(type_b, first + 3))
            elif method != PARALLELOGRAM and three_point_sw_relations():
                # rect3pt r1: SolidWorks (shots 39, 40, FINDINGS): Parallel on the first side and its opposite,
                # Perpendicular at both corners of the first side (same shape as Parallel x2 + Perpendicular x1)
                cs.append(Sketcher.Constraint("Parallel", first, first + 2))
                cs.append(Sketcher.Constraint("Perpendicular", first, first + 1))
                cs.append(Sketcher.Constraint("Perpendicular", first, first + 3))
            else:
                cs.append(Sketcher.Constraint("Parallel", first, first + 2))
                cs.append(Sketcher.Constraint("Parallel", first + 1, first + 3))
                if method != PARALLELOGRAM:
                    cs.append(Sketcher.Constraint("Perpendicular", first, first + 1))
            if square and not bare_rectangle():
                cs.append(Sketcher.Constraint("Equal", first, first + 1))
            point = None
            if lines:
                l1 = line(lines[0][0], lines[0][1], True)
                l2 = line(lines[1][0], lines[1][1], True)
                if frm == FROM_MIDPOINTS:
                    # each end at the Midpoint of a side
                    for geo, sides in ((l1, (0, 2)), (l2, (1, 3))):
                        for end, side in zip((I.START, I.END), sides):
                            cs.append(Sketcher.Constraint("Symmetric", first + side, I.START,
                                                                 first + side, I.END, geo, end))
                else:
                    cs.append(Sketcher.Constraint("Coincident", l1, I.START, first, I.START))
                    cs.append(Sketcher.Constraint("Coincident", l1, I.END, first + 2, I.START))
                    cs.append(Sketcher.Constraint("Coincident", l2, I.START, first + 1, I.START))
                    cs.append(Sketcher.Constraint("Coincident", l2, I.END, first + 3, I.START))
                if center is not None:
                    # the centre is the Midpoint of a construction line (package 29; the other one
                    # passes through it by the rectangle's own relations)
                    from .. import holewizard
                    # Hole Position includes the center instance until the user skips it.
                    guide = self.construction or holewizard.choices(sk) is None
                    point = self.add_geometry(Part.Point(App.Vector(center[0], center[1], 0)), guide)
                    if bare_rectangle() and param_bool(BARE_GROUP, "FwAutoOffBareCenterPoint", False):
                        pass        # autorel r1: Automatic relations off, the centre point stays free (SW read 02 G5)
                    elif method == CENTER and frm != FROM_MIDPOINTS and centre_on_diagonals():
                        # SolidWorks: Coincident with each diagonal (FwCenterRectOnDiagonals)
                        cs.append(Sketcher.Constraint("PointOnObject", point, I.START, l1))
                        cs.append(Sketcher.Constraint("PointOnObject", point, I.START, l2))
                    else:
                        cs.append(Sketcher.Constraint("Symmetric", l1, I.START, l1, I.END, point, I.START))
            sk.addConstraint(cs)
            if method in CENTERED:
                if point is not None:
                    self.add_relations(sug0, point, I.START)
            else:
                self.add_relations(sug0, first, I.START)
            if method in THREE_CLICKS:
                if method != THREE_CENTER:      # 3 Point Center's second click is no point of the sketch
                    self.add_relations(sug1, first, I.END)
                # the last click's relations go on the corner it placed (3 Point Corner and
                # Center take only the width from it: none unless the pointer is on a corner)
                hit = self._corner_at(c, last)
                if hit:
                    self.add_relations(sug2, first + hit[0], I.START)
            else:
                self.add_relations(sug1, first + 1, I.END)
            # solved by transaction() right after (review 1119 perf3: one solve a tool action)
            return first

        first = self.transaction("Add sketch box", body)
        self.select_new(range(first, first + 4))
        self._auto_edges = ({"Edge%d" % (i + 1) for i in range(first, first + 4)}
                            if param_bool(GENERAL_GROUP, "SelectNewRectangle", False) else set())
        self.finish_or_continue()

    def _key(self, key):
        from PySide import QtCore
        from .toolbase import escape_ends_tool
        edges = getattr(self, "_auto_edges", None)
        if key == QtCore.Qt.Key_Escape and edges and (escape_ends_tool() or self.is_first_state()):
            # Release just the automatic four-edge pick. Keep any new selection
            # the user made, and retain the group during continuous drawing.
            import FreeCADGui as Gui
            try:
                doc = self.sketch.Document.Name
                picks = Gui.Selection.getSelectionEx(doc)
                if (len(picks) == 1 and picks[0].ObjectName == self.sketch.Name
                        and set(picks[0].SubElementNames) == edges):
                    Gui.Selection.clearSelection(doc)
            except (AttributeError, RuntimeError, TypeError) as error:
                App.Console.PrintLog("Sketch rectangle selection: %s\n" % error)
        return super()._key(key)


def start_rectangle(method=CORNER):
    gdoc, sketch = edited_sketch()
    tool = RectangleTool(gdoc, sketch, method)
    tool.begin()
    return tool


def start_center_rectangle():
    return start_rectangle(CENTER)


def start_three_point_corner_rectangle():
    return start_rectangle(THREE_CORNER)


def start_three_point_center_rectangle():
    return start_rectangle(THREE_CENTER)


def start_parallelogram():
    return start_rectangle(PARALLELOGRAM)
