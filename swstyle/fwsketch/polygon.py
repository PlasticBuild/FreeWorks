# SPDX-License-Identifier: LGPL-2.1-or-later
"""Polygon on stock FreeCAD (DrawSketchHandlerPolygon.h + ProfileLib.RegularPolygon, with
package 31's "Inscribed circle").

Click the centre, then a point that sets the size and the turn (angle snapping from the centre);
U and J add and remove sides. With Mod/Sketcher/General PolygonInscribedCircle (FreeWorks sets
it: SolidWorks' default) the construction circle touches the middle of every side and the pointer
sits on a side's middle; off, the corners are on the circle (FreeCAD's way, SolidWorks'
"Circumscribed circle"). An even inscribed polygon gets an Angle between two sides in virtual
space instead of the last Equal, which would leave it free to flatten. The first click's relations
go to the circle's centre, the second's to the corner under the pointer (none with an inscribed
circle: the pointer is on a side's middle)."""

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
import Part
import Sketcher
from PySide import QtCore

from .vec import sub, length
from . import inference as I
from . import geom
from .toolbase import SketchTool, GENERAL_GROUP, param_bool, fmt_length, fmt_angle, edited_sketch, toward

EPS = 1e-9
PI = math.pi


def centre_free():
    """Mod/Sketcher/General FwPolygonCentreFree (default off): the centre click adds no relation to the sketch's own
    geometry. SolidWorks snap read 02 G22 lists none, but its list never shows points that were merged."""
    return param_bool(GENERAL_GROUP, "FwPolygonCentreFree", False)


def sw_rows():
    """Mod/Sketcher/General FwPolygonSwRows: a polygon is listed in two rows, as SolidWorks (GUI read 02 G21, G21b):
    Tangent for one side on the inscribed circle (Coincident for one corner on the circumscribed one) and Patterned."""
    return param_bool(GENERAL_GROUP, "FwPolygonSwRows", False)


def inscribed_circle():
    return param_bool(GENERAL_GROUP, "PolygonInscribedCircle", False)


CORNER_AT_CLICK_OPTION = "FwPolygonCornerAtClick"   # Mod/Sketcher/General bool, default on


def corner_at_click():
    """(on by default) SolidWorks: the second click is a CORNER of the polygon also with "Inscribed
    circle" (SW-READ-snap-gui-02 G21, -03 P1: a click level with the centre = the right-hand corner,
    flat sides top and bottom, the circle inside touching the sides). False = the earlier FreeWorks way,
    the middle of a side at the click."""
    return param_bool(GENERAL_GROUP, CORNER_AT_CLICK_OPTION, True)


def corner_for(centre, pointer, sides, inscribed):
    """The first corner for the pointer: the pointer itself, or with an inscribed circle the
    corner half a side before it (cornerFor) when FwPolygonCornerAtClick is off."""
    if not inscribed or sides < 3 or corner_at_click():
        return pointer
    half = PI / sides
    c, s, k = math.cos(-half), math.sin(-half), 1.0 / math.cos(half)
    d = sub(pointer, centre)
    return (centre[0] + k * (c * d[0] - s * d[1]), centre[1] + k * (s * d[0] + c * d[1]))


def corners_of(centre, corner, sides):
    d = sub(corner, centre)
    out = []
    for i in range(sides):
        a = 2.0 * PI * i / sides
        c, s = math.cos(a), math.sin(a)
        out.append((centre[0] + c * d[0] - s * d[1], centre[1] + c * d[1] + s * d[0]))
    return out


def make_regular_polygon(sketch, sides, centre, corner, construction=False, inscribed=False, add_geometry=None):
    """ProfileLib.RegularPolygon.makeRegularPolygon with package 31's inscribed circle; returns
    the geo indexes (the sides, then the construction circle)."""
    if sides < 3:
        raise ValueError("a polygon needs at least 3 sides")
    add_geometry = add_geometry or (lambda g, c: sketch.addGeometry(g, c))
    pts = corners_of(centre, corner, sides)
    geos = []
    for i in range(sides):
        a, b = pts[i], pts[(i + 1) % sides]
        geos.append(add_geometry(Part.LineSegment(App.Vector(a[0], a[1], 0), App.Vector(b[0], b[1], 0)), construction))
    radius = length(sub(corner, centre))
    circle_radius = radius * math.cos(PI / sides) if inscribed else radius
    circle = add_geometry(Part.Circle(App.Vector(centre[0], centre[1], 0), App.Vector(0, 0, 1), circle_radius), True)
    geos.append(circle)
    C = Sketcher.Constraint
    first = len(sketch.Constraints)
    cs = []             # one add for all: each add solves and redraws the whole sketch (review 1119 perf2)
    for i in range(sides):
        cs.append(C("Coincident", geos[i], I.END, geos[(i + 1) % sides], I.START))
    joints = first + len(cs)
    # with the sides touching the circle, an even polygon's last Equal follows from the others and
    # leaves it free to flatten like a rhombus: an angle between two sides holds it regular
    # (kept out of view in virtual space: SolidWorks shows no dimension there)
    even_inscribed = inscribed and sides % 2 == 0
    for i in range(sides - 2 if even_inscribed else sides - 1):
        cs.append(C("Equal", geos[0], geos[i + 1]))
    for i in range(sides):
        if inscribed:
            cs.append(C("Tangent", circle, geos[i]))
        else:
            cs.append(C("PointOnObject", geos[i], I.END, circle))
    index = None
    if even_inscribed:
        index = first + len(cs)
        cs.append(C("Angle", geos[0], geos[1], 2.0 * PI / sides))
    sketch.addConstraint(cs)
    if index is not None:
        sketch.setVirtualSpace(index, True)
    try:
        name_pattern(sketch, range(joints, len(sketch.Constraints)))
    except Exception as _fw_err:
        _fw_log("fwsketch/polygon.py:104", _fw_err)
    return geos


PATTERN = "Patterned"


def _pattern_numbers(sketch):
    out = set()
    for c in sketch.Constraints:
        group = pattern_group(c.Name)
        if group is not None:
            out.add(group)
    return out


def pattern_group(name):
    """The polygon a constraint named 'Patterned<k>_<i>' belongs to (k), else None."""
    if not name or not name.startswith(PATTERN):
        return None
    head, _, tail = name[len(PATTERN):].partition("_")
    return int(head) if head.isdigit() and tail.isdigit() else None


def name_pattern(sketch, indices):
    """SolidWorks ties a polygon's sides with one Patterned relation: the Equal sides and their
    touches on the circle are named Patterned<k>_<i> and listed, glyphed and deleted as one.
    The touches on the circle go to virtual space: SolidWorks shows one glyph per side."""
    used = _pattern_numbers(sketch)
    k = 0
    while k in used:
        k += 1
    n = 0
    for i in indices:
        c = sketch.Constraints[i]
        if c.Type not in ("Equal", "Tangent", "PointOnObject"):
            continue
        sketch.renameConstraint(i, "%s%d_%d" % (PATTERN, k, n))
        n += 1
        if c.Type != "Equal":
            try:
                sketch.setVirtualSpace(i, True)
            except Exception as _fw_err:
                _fw_log("fwsketch/polygon.py:147", _fw_err)
    return k


TOUCHES = ("Tangent", "PointOnObject")


class PatternRows:
    """One polygon's two rows. touches: the constraints holding its sides or corners to the construction circle,
    listed together as the first one's Tangent or Coincident, so that deleting the row frees the circle; held: all the
    others (the Equal sides, the hidden angle, touches on a hidden circle), listed as Patterned."""

    def __init__(self, touches, held, sides):
        self.touches, self.held, self.sides = tuple(touches), tuple(held), list(sides)


def pattern_rows(constraints, helpers=()):
    """[PatternRows] of the sketch's polygons. A copy of a polygon keeps the names of its relations: the members
    of one name are told apart by the geometry they join."""
    members = {}
    for i, c in enumerate(constraints):
        k = pattern_group(c.Name)
        if k is not None:
            members.setdefault(k, []).append(i)
    if not members:
        return []
    helpers = set(helpers)
    angles = [i for i, c in enumerate(constraints) if c.Type == "Angle" and c.InVirtualSpace and not c.Name]
    out = []
    for k in sorted(members):
        parts = []                      # [geometry ids, constraint indexes], one a polygon
        for i in members[k]:
            ids, mine = {constraints[i].First, constraints[i].Second}, [i]
            rest = []
            for part in parts:
                if part[0] & ids:
                    ids, mine = ids | part[0], part[1] + mine
                else:
                    rest.append(part)
            parts = rest + [[ids, mine]]
        for ids, mine in parts:
            mine.sort()
            equal = [i for i in mine if constraints[i].Type == "Equal"]
            on_circle = [i for i in mine if constraints[i].Type in TOUCHES]
            circles = {constraints[i].Second if constraints[i].Type == "PointOnObject" else constraints[i].First
                       for i in on_circle}
            touches = [i for i in on_circle if not {constraints[i].First, constraints[i].Second} & helpers]
            sides = sorted(ids - circles)
            angle = [i for i in angles if constraints[i].First in sides and constraints[i].Second in sides]
            held = equal + [i for i in on_circle if i not in touches] + angle if equal else []
            out.append(PatternRows(touches, held, sides))
    return out


def loosened(sketch, indices):
    """What hold_regular needs for the polygons that lose all their touches on the circle, but not their Equal sides,
    when the constraints indices are deleted."""
    if not sw_rows():
        return []
    from . import helpers
    gone, out = set(indices), []
    constraints = sketch.Constraints
    for row in pattern_rows(constraints, helpers.helper_ids(sketch)):
        if len(row.touches) > 1 and row.held and set(row.touches) <= gone and not set(row.held) & gone:
            out.append([constraints[i] for i in row.touches])
    return out


def hold_regular(sketch, freed):
    """SolidWorks' Patterned keeps the sides regular by itself. Here the touches on the circle do that together with
    the Equal sides, so when they are deleted (freed, from loosened) they go on to a hidden circle of the same size:
    the polygon stays regular and only the construction circle gets free."""
    from . import helpers
    C = Sketcher.Constraint
    for touches in freed:
        tangent = touches[0].Type == "Tangent"
        circle = touches[0].First if tangent else touches[0].Second
        g = sketch.Geometry[circle]
        if type(g) is not Part.Circle:
            continue
        h = helpers.add_helper(sketch, Part.Circle(g.Center, App.Vector(0, 0, 1), g.Radius), "polygon", len(touches) + 1)
        cs = [C("Coincident", h, I.MID, circle, I.MID)]
        for t in touches:
            c = C("Tangent", h, t.Second) if tangent else C("PointOnObject", t.First, int(t.FirstPos), h)
            c.Name = t.Name
            cs.append(c)
        since = len(sketch.Constraints)
        sketch.addConstraint(cs)
        sketch.setVirtualSpace(list(range(since, len(sketch.Constraints))), True)
    if freed:
        sketch.solve()      # a drag right after works on the last solve, which must know the hidden circle


class PolygonTool(SketchTool):
    TOOL_KEYS = SketchTool.TOOL_KEYS + (QtCore.Qt.Key_U, QtCore.Qt.Key_J)

    def __init__(self, gdoc, sketch, sides=6):
        super().__init__(gdoc, sketch)
        self.sides = max(3, int(sides))
        self.reset()

    def icon_name(self):
        return "Sketcher_Pointer_Regular_Polygon"

    def title(self):
        return "Polygon"

    def reset(self):
        super().reset()
        self._sw_preview([])
        self.centre = None
        self.corner = None
        self.radius = 0.0
        self.sug = [[], []]

    def _sw_preview(self, polylines):
        try:
            if self.scene is not None and "previewsw" in self.scene.sets:
                self.scene.lines("previewsw", polylines)
        except Exception as _fw_err:
            _fw_log("fwsketch/polygon.py:_sw_preview", _fw_err)

    def on_move(self, p, px):
        self.center_alignments = ()
        if self.state == self.FIRST:
            self.snapper.set_reference(None)
            d = self.snap(p, px)
            self.preview([])
            self._sw_preview([])
            self.readout(d.position, "")
            self.sug[0] = self.seek(d.position, (0.0, 0.0))
            return self.sug[0]
        self.snapper.set_reference(self.centre)
        d = self.snap(p, px, allow_angle=True)
        pos = d.position
        inscribed = inscribed_circle()
        self.corner = corner_for(self.centre, pos, self.sides, inscribed)
        self.radius = length(sub(self.corner, self.centre))
        circle_radius = self.radius * math.cos(PI / self.sides) if inscribed else self.radius
        from .scene import sw_readouts
        sw = sw_readouts()
        if self.radius > EPS:
            pts = corners_of(self.centre, self.corner, self.sides)
            if sw:
                # SolidWorks (shot 42a): the polygon and its radius line in yellow, no circle yet
                self.preview([])
                self._sw_preview([pts + [pts[0]], [self.centre, pos]])
            else:
                self.preview([pts + [pts[0]]], construction=[geom.circle_points(self.centre, circle_radius)],
                             points=[self.centre])
        else:
            self.preview([])
            self._sw_preview([])
        if sw:
            # the pointer's distance and direction from the centre, along the radius line (shot 42a)
            rel = sub(pos, self.centre)
            self.readout(pos, "%s, %s" % (fmt_length(length(rel)),
                                          fmt_angle(math.degrees(math.atan2(rel[1], rel[0])) % 360.0)))
        else:
            self.readout(pos, "%d sides, R = %s" % (self.sides, fmt_length(circle_radius)))
        self.sug[1] = [] if inscribed else self.seek(pos, (0.0, 0.0))
        self.center_alignments = self.center_level(d, self.centre)
        return self.sug[1]

    def on_key(self, key):
        if key == QtCore.Qt.Key_U:
            self.sides += 1
        elif key == QtCore.Qt.Key_J:
            self.sides = max(3, self.sides - 1)
        else:
            return False
        self._move()
        return True

    # --- on-screen numeric input (fix65): the radius of the construction circle ----------------
    def numeric_spec(self):
        if self.state != self.SECOND:
            return None
        cur = self.decision.position
        return ("Radius",), lambda v: toward(self.centre, cur, v[0]) if v[0] else None, ("radius",)

    def typed_dimensions(self, geos, typed):
        circle = next((g for g in reversed(geos) if type(self.sketch.Geometry[g]).__name__ == "Circle"), None)
        if circle is None or "radius" not in typed:
            return []
        return [Sketcher.Constraint("Radius", circle, typed["radius"])]

    def on_click(self, d):
        if self.state == self.FIRST:
            self.centre = d.position
            self.state = self.SECOND
            return
        if self.radius < EPS:
            return
        self._sw_preview([])
        sug0, sug1 = list(self.sug[0]), list(self.sug[1])
        centre, corner, sides, inscribed = self.centre, self.corner, self.sides, inscribed_circle()
        sk = self.sketch

        def body():
            geos = make_regular_polygon(sk, sides, centre, corner, self.construction, inscribed, self.add_geometry)
            centre_sug = sug0
            if centre_free():
                # not tied to the sketch's own geometry: it stays behind when that moves (the reading of snap read
                # 02 G22 before merged points were known); the origin and the axes keep their relation
                centre_sug = [g for g in sug0 if getattr(g, "geo", 0) in (-1, -2)]
            self.add_relations(centre_sug, geos[-1], I.MID)
            if not inscribed:
                self.add_relations(sug1, geos[-2], I.END)
            # solved by transaction() right after (review 1119 perf3: one solve a tool action)
            return geos

        geos = self.transaction("Add polygon", body)
        self.select_new(geos[:-1])
        self.finish_or_continue()


def start_polygon(sides=6):
    gdoc, sketch = edited_sketch()
    tool = PolygonTool(gdoc, sketch, sides)
    tool.begin()
    return tool
