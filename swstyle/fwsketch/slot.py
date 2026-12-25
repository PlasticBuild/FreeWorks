# SPDX-License-Identifier: LGPL-2.1-or-later
"""Straight Slot and Centerpoint Straight Slot on stock FreeCAD (DrawSketchHandlerSlot.h with
package 30's Centerpoint method).

Straight: click one end centre, click the other end centre (angle snapping from the first), click
the width. Two half-circle caps joined by two lines, Tangent at the four joins, the caps Equal.
Centerpoint: click the centre, click one end centre (the other mirrors it about the centre), click
the width. The same, plus SolidWorks' construction centerline from end centre to end centre with
the centre point as its Midpoint. The first click's relations go to the first cap's centre
(Straight) or the centre point (Centerpoint), the second click's to the second cap's centre; an
alignment (Horizontal, Vertical, Parallel, Perpendicular) goes to the first side line."""

import math

import FreeCAD as App
import Part
import Sketcher

from .vec import sub, add, mul, length
from . import inference as I
from . import relations as R
from . import geom
from .toolbase import SketchTool, fmt_length, fmt_angle, edited_sketch, toward

STRAIGHT, CENTERPOINT = "straight", "centerpoint"
ALIGNMENTS = ("Horizontal", "Vertical", "Parallel", "Perpendicular")
EPS = 1e-9
PI = math.pi


def V(p):
    return App.Vector(p[0], p[1], 0)


def slot_caps(start, second, radius):
    """The two half-circle caps of a straight slot: (centre, start angle, end angle) each, the
    first at start facing away from second (createShape)."""
    angle = math.atan2(second[1] - start[1], second[0] - start[0])
    return ((start, PI / 2 + angle, 1.5 * PI + angle), (second, 1.5 * PI + angle, 2.5 * PI + angle))


def slot_outline(start, second, radius):
    """A closed polyline around the slot for the preview."""
    (c1, a0, a1), (c2, b0, b1) = slot_caps(start, second, radius)
    pts1 = geom.arc_points(c1, radius, a0, a1 - a0)
    pts2 = geom.arc_points(c2, radius, b0, b1 - b0)
    return pts1 + pts2 + [pts1[0]]


def width_radius(start, second, length_, pos):
    """The cap radius for the pointer at pos while the width is picked: its distance to the
    centerline between the end centres, or to the nearer end centre beyond them (SeekThird)."""
    l1 = length(sub(pos, start))
    l2 = length(sub(pos, second))
    if l1 * l1 + length_ * length_ > l2 * l2 and l2 * l2 + length_ * length_ > l1 * l1:
        return abs((second[1] - start[1]) * pos[0] - (second[0] - start[0]) * pos[1]
                   + second[0] * start[1] - second[1] * start[0]) / length_
    return min(l1, l2)


def add_straight_slot(sketch, start, second, radius, centerpoint=None, construction=False, add_geometry=None):
    """Write the slot's geometry and relations into sketch; returns the first geo index. With
    centerpoint, the construction centerline and the centre point follow (indexes first + 4 and
    first + 5)."""
    add_geometry = add_geometry or (lambda g, c: sketch.addGeometry(g, c))
    (c1, a0, a1), (c2, b0, b1) = slot_caps(start, second, radius)
    arc1 = Part.ArcOfCircle(Part.Circle(V(c1), App.Vector(0, 0, 1), radius), a0, a1)
    arc2 = Part.ArcOfCircle(Part.Circle(V(c2), App.Vector(0, 0, 1), radius), b0, b1)
    first = add_geometry(arc1, construction)
    add_geometry(arc2, construction)
    p11, p12 = arc1.StartPoint, arc1.EndPoint
    p21, p22 = arc2.StartPoint, arc2.EndPoint
    add_geometry(Part.LineSegment(p11, p22), construction)
    add_geometry(Part.LineSegment(p12, p21), construction)
    cs = []         # one add for all: each add solves and redraws the whole sketch (review 1119 perf2)
    if centerpoint is not None:
        add_geometry(Part.LineSegment(V(start), V(second)), True)
        add_geometry(Part.Point(V(centerpoint)), True)
        cs.append(Sketcher.Constraint("Coincident", first + 4, I.START, first, I.MID))
        cs.append(Sketcher.Constraint("Coincident", first + 4, I.END, first + 1, I.MID))
        cs.append(Sketcher.Constraint("Symmetric", first + 4, I.START, first + 4, I.END, first + 5, I.START))
    cs.append(Sketcher.Constraint("Tangent", first, I.START, first + 2, I.START))
    cs.append(Sketcher.Constraint("Tangent", first, I.END, first + 3, I.START))
    cs.append(Sketcher.Constraint("Tangent", first + 1, I.END, first + 2, I.END))
    cs.append(Sketcher.Constraint("Tangent", first + 1, I.START, first + 3, I.END))
    cs.append(Sketcher.Constraint("Equal", first, first + 1))
    since = len(sketch.Constraints)
    from . import helpers
    helpers.name_slot_own(sketch, cs)
    sketch.addConstraint(cs)
    helpers.hide_tool_relations(sketch, since)
    return first


GENERAL = "User parameter:BaseApp/Preferences/Mod/Sketcher/General"   # the Slot page's options


def align_on_centerline():
    """SolidWorks puts a straight slot's Horizontal / Vertical (and any alignment from the second click)
    on the construction centerline, not on a side (sw-snap-02 t01, t03 auto_on: Horizontal on the
    centerline). Off by default: the side line takes it. Mod/Sketcher/General FwSlotAlignCenterline."""
    try:
        return App.ParamGet(GENERAL).GetBool("FwSlotAlignCenterline", False)
    except Exception:
        return False


def slot_add_dimensions():
    try:
        return App.ParamGet(GENERAL).GetBool("SlotAddDimensions", False)
    except Exception:
        return False


def slot_overall():
    try:
        return App.ParamGet(GENERAL).GetString("SlotLength", "Center to Center") == "Overall Length"
    except Exception:
        return False


def add_slot_dimensions(sketch, first, axis, start, second, radius):
    """The Slot page's Add dimensions: the length (Center to Center on the centerline, or Overall
    Length on a construction line through both caps) and the width across the first cap."""
    try:
        if slot_overall():
            d = sub(second, start)
            n = length(d)
            u = (d[0] / n, d[1] / n)
            a = (start[0] - u[0] * radius, start[1] - u[1] * radius)
            b = (second[0] + u[0] * radius, second[1] + u[1] * radius)
            outer = sketch.addGeometry(Part.LineSegment(V(a), V(b)), True)
            cs = [Sketcher.Constraint("PointOnObject", outer, I.START, first)]     # one add for all: each add solves and redraws the whole sketch (review 1119 perf2)
            cs.append(Sketcher.Constraint("PointOnObject", outer, I.END, first + 1))
            cs.append(Sketcher.Constraint("PointOnObject", first, I.MID, outer))
            cs.append(Sketcher.Constraint("PointOnObject", first + 1, I.MID, outer))
            from . import helpers
            helpers.name_slot_own(sketch, cs)
            cs.append(Sketcher.Constraint("Distance", outer, n + 2 * radius))
        else:
            cs = [Sketcher.Constraint("Distance", axis, length(sub(second, start)))]
        cs.append(Sketcher.Constraint("Distance", first + 2, I.START, first + 3, I.START, 2 * radius))
        sketch.addConstraint(cs)
    except Exception as e:
        App.Console.PrintLog("FreeCAD slot dimensions: %s\n" % e)


class _UnsolvedSlot(Exception):
    pass


class SlotTool(SketchTool):
    def __init__(self, gdoc, sketch, method=STRAIGHT):
        super().__init__(gdoc, sketch)
        self.method = method
        self.reset()

    def icon_name(self):
        return "Sketcher_Pointer_Slot"

    def title(self):
        return "Centerpoint Straight Slot" if self.method == CENTERPOINT else "Straight Slot"

    def reset(self):
        super().reset()
        self._width_token = object()
        self._panel_length = False
        self.width_warning = ""
        self.anchor = None       # the first click: an end centre, or the centre
        self.start = None        # the first cap's centre
        self.second = None       # the second cap's centre
        self.length = 0.0
        self.radius = 1.0
        self.sug = [[], []]

    def on_move(self, p, px):
        if self.state == self.FIRST:
            self.snapper.set_reference(None)
            d = self.snap(p, px)
            self.preview([])
            self.readout(d.position, "")
            self.sug[0] = self.seek(d.position, (0.0, 0.0))
            return self.sug[0]
        if self.state == self.SECOND:
            self.snapper.set_reference(self.anchor)
            d = self.snap(p, px, allow_angle=True)
            pos = d.position
            self.second = pos
            self.start = sub(mul(self.anchor, 2.0), pos) if self.method == CENTERPOINT else self.anchor
            self.length = length(sub(self.second, self.start))
            self.radius = self.length * 0.2   # a fifth of the length until the width is picked
            self._preview()
            seg = sub(pos, self.anchor)
            self.readout(pos, "%s, %s" % (fmt_length(length(seg)),
                                          fmt_angle(math.degrees(math.atan2(seg[1], seg[0])) % 360.0)))
            self.sug[1] = self.seek(pos, seg, R.VERTEX_NO_TANGENCY)
            return self.sug[1]
        self.snapper.set_reference(None)
        d = self.snap(p, px, allow_angle=False)
        if self.length > EPS:
            self.radius = width_radius(self.start, self.second, self.length, d.position)
        self._preview()
        self.readout(d.position, "R = %s" % fmt_length(self.radius))
        return []

    def _preview(self):
        if self.length < EPS or self.radius < EPS:
            self.preview([])
            return
        construction = [[self.start, self.second]] if self.method == CENTERPOINT else []
        points = [self.anchor] if self.method == CENTERPOINT else []
        from . import helpers
        if self.method != CENTERPOINT and helpers.hide_tool_relations_on():
            # SolidWorks' Straight Slot preview (shot 43b): the construction centreline and its middle point
            construction = [[self.start, self.second]]
            points = [((self.start[0] + self.second[0]) / 2.0, (self.start[1] + self.second[1]) / 2.0)]
        self.preview([slot_outline(self.start, self.second, self.radius)], construction=construction, points=points)

    # --- on-screen numeric input (fix65) ---------------------------------------------------------
    def numeric_spec(self):
        cur = self.decision.position
        if self.state == self.SECOND:
            k = 0.5 if self.method == CENTERPOINT else 1.0
            return ("Length",), lambda v: toward(self.anchor, cur, v[0] * k) if v[0] else None, ("length",)
        if self.state == self.THIRD and self.length > EPS:
            s0, s1 = self.start, self.second
            mid = mul(add(s0, s1), 0.5)
            ux, uy = (s1[0] - s0[0]) / self.length, (s1[1] - s0[1]) / self.length
            n = (-uy, ux)
            side = -1.0 if (cur[0] - mid[0]) * n[0] + (cur[1] - mid[1]) * n[1] < 0 else 1.0
            return ("Width",), lambda v: add(mid, mul(n, side * v[0] / 2.0)) if v[0] else None, ("width",)
        return None

    def typed_dimensions(self, geos, typed):
        if slot_add_dimensions() or len(geos) < 2:
            return []          # the page's Add dimensions already keeps both
        first = geos[0]
        out = []
        if "length" in typed:
            out.append(Sketcher.Constraint("Distance", first, I.MID, first + 1, I.MID, typed["length"]))
        if "width" in typed:
            out.append(Sketcher.Constraint("Diameter", first, typed["width"]))
        return out

    def pending_length_target(self):
        if (self.state == self.SECOND or self.state == self.THIRD and self._panel_length) and getattr(self, "numeric", None) is None:
            return self._width_token

    def accept_length(self, distance):
        """Place the second cap along the indicated direction, then wait for width."""
        if self.pending_length_target() is None:
            raise ValueError("Pick the first slot point before entering the length.")
        centerpoint = self.method == CENTERPOINT
        previous = self.second
        end = toward(self.anchor, previous, distance * (0.5 if centerpoint else 1.0))
        start = sub(mul(self.anchor, 2.0), end) if centerpoint else self.anchor
        if length(sub(end, start)) <= 2e-7:
            raise ValueError("Enter a longer slot.")
        if previous is None or length(sub(previous, end)) > EPS:
            # Keep the direction only. A relation to the old hover point
            # here would pull an existing endpoint along with the new cap.
            self.sug[1] = [s for s in self.sug[1] if s.type in ("Parallel", "Perpendicular")
                           or (s.type in ("Horizontal", "Vertical") and s.geo == I.GEO_UNDEF)]
        self.start, self.second = start, end
        self.length = length(sub(end, start))
        if self.state == self.SECOND:
            self.radius = self.length * 0.2
        self._panel_length = True
        self.width_warning = ""
        self.state = self.THIRD
        self.snapper.set_reference(None)
        self.suggestions = []
        self._preview()
        self.readout(end, "Length = %s" % fmt_length(self.length))

    def pending_width_target(self):
        if self.state == self.THIRD and self.length > EPS and getattr(self, "numeric", None) is None:
            return self._width_token

    def accept_width(self, width):
        if self.pending_width_target() is None:
            raise ValueError("Finish picking the slot ends first.")
        self.radius = width * 0.5
        self.on_click(self.decision, panel_width=True)

    def on_click(self, d, panel_width=False):
        if self.state == self.FIRST:
            self.anchor = d.position
            self.state = self.SECOND
            self.snapper.set_reference(self.anchor)
            return
        if self.state == self.SECOND:
            if self.length < EPS:
                return
            self.state = self.THIRD
            return
        if self.length < EPS or self.radius < EPS:
            return
        sug0, sug1 = list(self.sug[0]), list(self.sug[1])
        # as a line: Horizontal from the origin keeps the H, not the end's relation to the X axis
        R.remove_redundant_hv(self.sketch, sug0, sug1, self.snapper.geometry, self.start, self.second)
        align = [s for s in sug1 if s.type in ALIGNMENTS]
        # the centre line is what was drawn along the tangent: a Tangent on the cap pushed the circle away
        tangents = [s for s in sug1 if s.type == "Tangent" and s.pos == I.NONE and s.geo >= 0]
        rest = [s for s in sug1 if s.type not in ALIGNMENTS and s not in tangents]
        start, second, radius = self.start, self.second, self.radius
        centre = self.anchor if self.method == CENTERPOINT else None
        sk = self.sketch

        def body():
            first = add_straight_slot(sk, start, second, radius, centre, self.construction, self.add_geometry)
            if centre is None:
                # SolidWorks' straight slot has the construction centerline from end centre to end centre too
                axis = self.add_geometry(Part.LineSegment(V(start), V(second)), True)
                sk.addConstraint([Sketcher.Constraint("Coincident", axis, I.START, first, I.MID),
                                  Sketcher.Constraint("Coincident", axis, I.END, first + 1, I.MID)])
            else:
                axis = first + 4
            if slot_add_dimensions():
                add_slot_dimensions(sk, first, axis, start, second, radius)
            if centre is not None:
                self.add_relations(sug0, first + 5, I.START)
            else:
                self.add_relations(sug0, first, I.MID)
            self.add_relations(rest, first + 1, I.MID)
            # alignments go to the side, not the cap; to the centerline as in SolidWorks (FwSlotAlignCenterline)
            self.add_relations(align, axis if align_on_centerline() else first + 2, I.NONE)
            from .toolbase import automatic_relations
            for s in tangents if automatic_relations() else ():
                on_start = any(h.geo == s.geo and h.type in R.HOLDS for h in sug0)
                via = ((first, I.MID) if centre is None else (first + 5, I.START)) if on_start else (first + 1, I.MID)
                R.add_without_redundancy(sk, [R.Pending("Tangent", axis, I.NONE, s.geo, I.NONE, *via)])
            # Check a typed width before committing the document transaction.
            # The normal post-commit solve would be too late to retry it.
            if panel_width or self._panel_length:
                if sk.solve() != 0:
                    raise _UnsolvedSlot
                R.mark_solved(sk)
            return first

        before = len(self.created)
        try:
            first = self.transaction("Add slot", body)
        except _UnsolvedSlot:
            del self.created[before:]
            sk.solve()
            self.snapper.sketch_changed()
            self.width_warning = ("The sketch could not solve this slot. Try a different length or width."
                                  if self._panel_length else
                                  "The sketch could not solve this slot. Try a different width.")
            if panel_width:
                raise ValueError(self.width_warning) from None
            self.readout(d.position, self.width_warning)
            return
        self.select_new(range(first, first + 4))
        self.finish_or_continue()


def start_slot(method=STRAIGHT):
    gdoc, sketch = edited_sketch()
    tool = SlotTool(gdoc, sketch, method)
    tool.begin()
    return tool


def start_centerpoint_slot():
    return start_slot(CENTERPOINT)
