# SPDX-License-Identifier: LGPL-2.1-or-later
"""Centerpoint Arc Slot (FreeCAD's arc slot, "Arc ends"), its "Flat ends" variant and
SolidWorks' 3 Point Arc Slot on stock FreeCAD (DrawSketchHandlerArcSlot.h with package 30's
three point method).

Arc ends / flat ends: click the centre, a start point (the radius), an end point (the arc's
sweep, angle snapping from the centre), then the width. Three point: click the arc's start, its
end, a point on the arc (which picks the side and the bulge), then the width. Arc ends: an outer
arc, two half-circle caps and an inner arc, all tangent, the arcs about one centre. Flat ends: the
arc, two radial lines and an inner arc. The clicks' relations go to the centre and the caps'
centres (arc ends, three point) or the arc's ends (flat ends); the point on the arc gets none."""

import math

import FreeCAD as App
import Part
import Sketcher

from .vec import sub, add, mul, length, unit
from . import inference as I
from . import geom
from . import relations as R
from .toolbase import SketchTool, fmt_length, fmt_angle, edited_sketch

ARC_ENDS, FLAT_ENDS, THREE_POINT = "arc_ends", "flat_ends", "three_point"
FOURTH = 3
EPS = 1e-9
PI = math.pi


def V(p):
    return App.Vector(p[0], p[1], 0)


def arc_through_three_points(a, b, c):
    """The arc from a to b through c (arcThroughThreePoints): (centre, radius, start angle of a,
    signed sweep from a passing c), None when the three are in a line."""
    size = max(length(sub(b, a)), length(sub(c, a)), length(sub(c, b)))
    centre = geom.circumcenter(a, b, c, min_det=1e-7 * max(1.0, size))
    if centre is None:
        return None
    radius = length(sub(a, centre))
    start_angle = math.atan2(a[1] - centre[1], a[0] - centre[0])

    def ccw(q):
        angle = math.atan2(q[1] - centre[1], q[0] - centre[0]) - start_angle
        while angle < 0:
            angle += 2 * PI
        while angle >= 2 * PI:
            angle -= 2 * PI
        return angle

    sweep = ccw(b)
    arc_angle = sweep if ccw(c) < sweep else sweep - 2 * PI
    return centre, radius, start_angle, arc_angle


def arc_slot_shape(method, centre, start, end, radius, r, start_angle, end_angle, reversed_):
    """The slot's pieces as (kind, params) in geometry order (createShape): ("arc", centre,
    radius, a0, a1) or ("line", p, q)."""
    pieces = []
    if method in (ARC_ENDS, THREE_POINT):
        pieces.append(("arc", centre, radius + r, start_angle, end_angle))
        pieces.append(("arc", start, r, end_angle if reversed_ else start_angle + PI,
                       end_angle + PI if reversed_ else start_angle + 2 * PI))
        pieces.append(("arc", end, r, start_angle + PI if reversed_ else end_angle,
                       start_angle + 2 * PI if reversed_ else end_angle + PI))
        if radius - r > EPS:
            pieces.append(("arc", centre, radius - r, start_angle, end_angle))
        return pieces
    p11 = add(centre, (radius * math.cos(start_angle), radius * math.sin(start_angle)))
    p12 = add(centre, (radius * math.cos(end_angle), radius * math.sin(end_angle)))
    pieces.append(("arc", centre, radius, start_angle, end_angle))
    if r > EPS:
        p21 = add(centre, (r * math.cos(start_angle), r * math.sin(start_angle)))
        p22 = add(centre, (r * math.cos(end_angle), r * math.sin(end_angle)))
        pieces.append(("line", p11, p21))
        pieces.append(("line", p12, p22))
        pieces.append(("arc", centre, r, start_angle, end_angle))   # last, so it may be left out
    else:
        pieces.append(("line", p11, centre))
        pieces.append(("line", p12, centre))
    return pieces


def piece_points(piece):
    if piece[0] == "arc":
        _, c, rad, a0, a1 = piece
        return geom.arc_points(c, rad, a0, a1 - a0)
    return [piece[1], piece[2]]


def add_arc_slot(sketch, method, pieces, reversed_, construction=False, add_geometry=None):
    """Write the pieces and the slot's own relations; returns the first geo index."""
    add_geometry = add_geometry or (lambda g, c: sketch.addGeometry(g, c))
    first = None
    for piece in pieces:
        if piece[0] == "arc":
            _, c, rad, a0, a1 = piece
            g = Part.ArcOfCircle(Part.Circle(V(c), App.Vector(0, 0, 1), rad), a0, a1)
        else:
            g = Part.LineSegment(V(piece[1]), V(piece[2]))
        geo = add_geometry(g, construction)
        first = geo if first is None else first
    C = Sketcher.Constraint
    cs = []         # one add for all: each add solves and redraws the whole sketch (review 1119 perf2)
    if method in (ARC_ENDS, THREE_POINT):
        all_arcs = len(pieces) == 4
        pos1 = I.START if reversed_ else I.END
        pos2 = I.END if reversed_ else I.START
        if all_arcs:
            cs.append(C("Coincident", first, I.MID, first + 3, I.MID))
            cs.append(C("Tangent", first + 3, pos1, first + 2, pos1))
            cs.append(C("Tangent", first + 3, pos2, first + 1, pos2))
        else:
            cs.append(C("Coincident", first, I.MID, first + 1, pos2))
            cs.append(C("Coincident", first, I.MID, first + 2, pos1))
        cs.append(C("Tangent", first, pos1, first + 2, pos2))
        cs.append(C("Tangent", first, pos2, first + 1, pos1))
    else:
        all_geos = len(pieces) == 4
        cs.append(C("Perpendicular", first, first + 1))
        cs.append(C("Perpendicular", first, first + 2))
        cs.append(C("Coincident", first, I.START, first + 1, I.START))
        cs.append(C("Coincident", first, I.END, first + 2, I.START))
        if all_geos:
            cs.append(C("Coincident", first, I.MID, first + 3, I.MID))
            cs.append(C("Coincident", first + 3, I.START, first + 1, I.END))
            cs.append(C("Coincident", first + 3, I.END, first + 2, I.END))
        else:
            cs.append(C("Coincident", first, I.MID, first + 1, I.END))
            cs.append(C("Coincident", first, I.MID, first + 2, I.END))
    since = len(sketch.Constraints)
    from . import helpers
    helpers.name_slot_own(sketch, cs)
    sketch.addConstraint(cs)
    helpers.hide_tool_relations(sketch, since)
    return first


class _UnsolvedSlot(Exception):
    """The slot failed its own solve inside the placement transaction."""


def drop_redundant(sketch, since):
    """With the centre arc in, a reversed slot's own concentric relation (the first one it adds,
    at index since) is implied: take it out when the solver finds the set redundant. The solver
    does not always name that one, so it is the one taken out, and only when that clears it."""
    status = sketch.solve()
    if not list(sketch.RedundantConstraints):
        return status
    c = sketch.Constraints[since]
    if c.Type != "Coincident":
        return status
    sketch.delConstraint(since)
    status = sketch.solve()
    if list(sketch.RedundantConstraints):
        sketch.addConstraint(c)      # not that: put it back as it was
        status = sketch.solve()
    return status


def add_centre_arc(sketch, pieces, first, add_geometry=None, since=None, dimensions=False):
    """SolidWorks' construction centre arc of an arc slot: round the slot's centre, from one cap
    centre to the other (tester SK7-06: no curved centerline). Returns its geo id, or None."""
    add_geometry = add_geometry or (lambda g, c: sketch.addGeometry(g, c))
    _, c, outer, a0, a1 = pieces[0]
    r = pieces[1][2]
    rc = outer - r
    if rc <= EPS:
        return None
    g = add_geometry(Part.ArcOfCircle(Part.Circle(V(c), App.Vector(0, 0, 1), rc), a0, a1), True)
    C = Sketcher.Constraint
    cs = [C("Coincident", g, I.MID, first, I.MID)]     # one add: each add solves and redraws (review 1119 perf2)
    ends = {}
    for cap in (first + 1, first + 2):
        q = sketch.getPoint(cap, I.MID)
        ends[cap] = I.START if (sketch.getPoint(g, I.START) - q).Length <= (sketch.getPoint(g, I.END) - q).Length else I.END
    # one end on a hidden line from the slot centre to its cap centre, not Coincident with it: the
    # cap centres are already as far from the slot centre, so a second Coincident is one equation
    # too many (partially redundant; every solve of the sketch about 0.1 s slower, review 1119)
    from . import helpers
    line, held = helpers.slot_centre_line(sketch, (first, I.MID), first + 1)
    if line is not None:
        cs.append(C("PointOnObject", g, ends[first + 1], line))
    else:
        cs.append(C("Coincident", g, ends[first + 1], first + 1, I.MID))
    cs.append(C("Coincident", g, ends[first + 2], first + 2, I.MID))
    if dimensions:
        # The preview already gives both dimensions. Include them in the
        # centre arc batch rather than solving the whole sketch twice more.
        cs.append(C("Radius", g, rc))
        cs.append(C("Distance", first + 1, I.START, first + 1, I.END, 2 * r))
    helpers.name_slot_own(sketch, cs)
    sketch.addConstraint(cs)
    if dimensions and len(pieces) == 3:
        # Both cap ends meet at the centre. Width is then determined by
        # the driving path radius and must be a reference dimension.
        sketch.setDriving(sketch.ConstraintCount - 1, False)
    if line is not None:
        helpers.hide_helper_relations(sketch, line)
    if since is not None:
        status = drop_redundant(sketch, since)
    else:
        status = sketch.solve()
    # Failed convergence can have empty conflict and redundancy lists.
    # Deleting the centre arc alone could leave an unsolved outline behind.
    if status or list(sketch.RedundantConstraints) or list(sketch.ConflictingConstraints):
        raise _UnsolvedSlot
    R.mark_solved(sketch)
    return g


class ArcSlotTool(SketchTool):
    def __init__(self, gdoc, sketch, method=ARC_ENDS):
        super().__init__(gdoc, sketch)
        self.method = method
        self.reset()

    def icon_name(self):
        return "Sketcher_Pointer_Create_RectangleSlot" if self.method == FLAT_ENDS else "Sketcher_Pointer_Create_ArcSlot"

    def title(self):
        return {ARC_ENDS: "Centerpoint Arc Slot", FLAT_ENDS: "Flat Ends Arc Slot",
                THREE_POINT: "3 Point Arc Slot"}[self.method]

    def reset(self):
        super().reset()
        self.centre = None
        self.start = None        # on the arc: the first cap's centre
        self.end_point = None          # the second cap's centre
        self.radius = 0.0        # of the arc through the caps' centres
        self.r = 0.0             # the caps' radius (half the width)
        self.start_angle = 0.0
        self.start_angle_backup = 0.0
        self.end_angle = 0.0
        self.arc_angle = 0.0
        self._last_sweep = 0.0
        self.reversed = False
        self.pieces = []
        self.width_warning = ""
        self._failed_width = None
        self._width_token = object()
        self.sug = [[], [], []]

    # --- the pointer ---------------------------------------------------------------------------
    def on_move(self, p, px):
        if self.state == self.FIRST:
            self.snapper.set_reference(None)
            d = self.snap(p, px)
            self.preview([])
            self.readout(d.position, "")
            self.sug[0] = self.seek(d.position, (0.0, 0.0))
            return self.sug[0]
        if self.method == THREE_POINT:
            return self._move_three_point(p, px)
        return self._move_centre(p, px)

    def _move_centre(self, p, px):
        if self.state in (self.SECOND, self.THIRD):
            self.snapper.set_reference(self.centre)
            d = self.snap(p, px, allow_angle=True)
        else:
            self.snapper.set_reference(None)
            d = self.snap(p, px, allow_angle=False)
        pos = d.position
        if self.state == self.SECOND:
            self.start = pos
            self.start_angle = math.atan2(pos[1] - self.centre[1], pos[0] - self.centre[0])
            self.start_angle_backup = self.start_angle
            self.radius = length(sub(pos, self.centre))
            if self.radius > EPS:
                self.preview([geom.circle_points(self.centre, self.radius)], construction=[[self.centre, pos]],
                             points=[self.centre])
            else:
                self.preview([])
            self.readout(pos, fmt_length(self.radius))
            self.sug[1] = self.seek(pos, (0.0, 0.0))
            return self.sug[1]
        if self.state == self.THIRD:
            self.start_angle = self.start_angle_backup
            self.arc_angle = geom.center_arc_pick(self.centre, self.start_angle, pos, self._last_sweep)
            if not self.arc_angle:
                self.end_point = None
                self.r = 0.0
                self.pieces = []
                self.sug[2] = []
                self.preview([])
                self.readout(pos, "Pick a different end direction.")
                return []
            self._last_sweep = self.arc_angle
            self.end_point = add(self.centre, mul(unit(sub(pos, self.centre)), self.radius))
            self.r = self.radius / 10.0 if self.method == ARC_ENDS else self.radius * 1.2
            self._reverse_if_necessary()
            self._preview()
            self.readout(pos, fmt_angle(math.degrees(self.arc_angle)))
            # the end sits on the circle from the second click: the snap holds it only when it is
            # there, or the click pulls the radius and drags what is drawn (as the Centerpoint Arc, fix220)
            near = max(2.0 * self.snapper.pixel_size, 1e-6 * max(1.0, self.radius))
            end = getattr(self, "end_point", None)
            self.sug[2] = self.seek(pos, (0.0, 0.0)) if end is not None and length(sub(end, pos)) <= near else []
            return self.sug[2]
        if self.method == ARC_ENDS:
            self.r = min(self.radius, abs(self.radius - length(sub(pos, self.centre))))
        else:
            self.r = length(sub(pos, self.centre))
        self._preview()
        self.readout(pos, self.width_warning or "R = %s" % fmt_length(self.r))
        return []

    def _move_three_point(self, p, px):
        if self.state == self.SECOND:
            self.snapper.set_reference(self.start)
            d = self.snap(p, px, allow_angle=True)
        else:
            self.snapper.set_reference(None)
            d = self.snap(p, px, allow_angle=False)
        pos = d.position
        if self.state == self.SECOND:
            self.end_point = pos
            self.radius = length(sub(pos, self.start)) / 2.0   # only to tell a real arc
            self.preview([], construction=[[self.start, pos]] if self.radius > EPS else [])
            self.readout(pos, fmt_length(2.0 * self.radius))
            self.sug[1] = self.seek(pos, (0.0, 0.0))
            return self.sug[1]
        if self.state == self.THIRD:
            found = arc_through_three_points(self.start, self.end_point, pos)
            if found is None:
                self.centre = None
                self.arc_angle = self.radius = self.r = 0.0
                self.pieces = []
                self.preview([], construction=[[self.start, self.end_point]])
                self.readout(pos, "Pick a point off the line.")
                return []
            self.centre, self.radius, self.start_angle, self.arc_angle = found
            self.start_angle_backup = self.start_angle
            self.r = self.radius / 10.0
            self._reverse_if_necessary()
            self._preview()
            self.readout(pos, "R = %s" % fmt_length(self.radius))
            return []
        self.r = min(self.radius, abs(self.radius - length(sub(pos, self.centre))))
        self._preview()
        self.readout(pos, self.width_warning or "R = %s" % fmt_length(self.r))
        return []

    def _reverse_if_necessary(self):
        if self.arc_angle > 0:
            self.end_angle = self.start_angle + self.arc_angle
            self.reversed = False
        else:
            self.end_angle = self.start_angle
            self.start_angle = self.start_angle + self.arc_angle
            self.reversed = True

    def _shape(self):
        if self.radius < EPS or abs(self.arc_angle) < EPS:
            return []
        self.width_warning = ""
        if self.method != FLAT_ENDS:
            spacing = length(sub(self.start, self.end_point))
            if geom.slot_ends_overlap(self.arc_angle, spacing, self.r):
                if self.state == FOURTH:
                    self.width_warning = "The slot ends overlap. Pick a smaller width."
                    return []
                # Width is still only a suggestion while choosing the sweep.
                self.r = spacing * 0.25
            if self.state == FOURTH:
                if self._failed_width == self.r:
                    self.width_warning = "The sketch could not solve this slot. Try a different width."
                    return []
                self._failed_width = None
                if self.r <= 1e-7 or EPS < self.radius - self.r <= 1e-7:
                    self.width_warning = "The slot edge is too small. Pick a different width."
                    return []
            if self.r < EPS:
                return []
        return arc_slot_shape(self.method, self.centre, self.start, self.end_point, self.radius, self.r,
                              self.start_angle, self.end_angle, self.reversed)

    def _preview(self):
        self.pieces = self._shape()
        points = [self.centre] if self.centre is not None else []
        if self.width_warning:
            path = geom.arc_points(self.centre, self.radius, self.start_angle, abs(self.arc_angle))
            self.preview([], construction=[path], points=points + [self.start, self.end_point])
        else:
            self.preview([piece_points(piece) for piece in self.pieces], points=points)

    def pending_width_target(self):
        if self.state == FOURTH and self.method in (ARC_ENDS, THREE_POINT):
            return self._width_token

    def accept_width(self, width):
        """The panel specifies the full width, independent of the hover point."""
        if self.pending_width_target() is None:
            raise ValueError("Finish picking the slot path first.")
        if width > 2 * self.radius + 1e-9:
            raise ValueError("The slot width cannot exceed the path diameter.")
        self.r = min(width * 0.5, self.radius)
        before = self.sketch.GeometryCount
        self.on_click(self.decision)
        if self.sketch.GeometryCount == before:
            raise ValueError(self.width_warning or "Choose a different slot width.")

    # --- the clicks ----------------------------------------------------------------------------
    def on_click(self, d):
        if self.state == self.FIRST:
            if self.method == THREE_POINT:
                self.start = d.position
            else:
                self.centre = d.position
            self.state = self.SECOND
            return
        if self.state == self.SECOND:
            if self.radius < EPS:
                return
            self.state = self.THIRD
            self.arc_angle = 0.0
            return
        if self.state == self.THIRD:
            if abs(self.arc_angle) < EPS:
                return
            self.state = FOURTH
            return
        if self.method == FLAT_ENDS:
            if abs(self.radius - self.r) < EPS:
                return
        elif self.r < EPS:
            return
        pieces = self._shape()
        if not pieces:
            return
        sugs = [list(s) for s in self.sug]
        method, reversed_, positive = self.method, self.reversed, self.arc_angle > 0
        sk = self.sketch

        def body():
            since = len(sk.Constraints)
            first = add_arc_slot(sk, method, pieces, reversed_, self.construction, self.add_geometry)
            if method in (THREE_POINT, ARC_ENDS):
                from .slot import slot_add_dimensions
                add_centre_arc(sk, pieces, first, self.add_geometry, since, slot_add_dimensions())
            if method == THREE_POINT:
                self.add_relations(sugs[0], first + 1, I.MID)
                self.add_relations(sugs[1], first + 2, I.MID)
            elif method == ARC_ENDS:
                self.add_relations(sugs[0], first, I.MID)
                self.add_relations(sugs[1], first + 1, I.MID)
                self.add_relations(sugs[2], first + 2, I.MID)
            else:
                self.add_relations(sugs[0], first, I.MID)
                self.add_relations(sugs[1], first, I.START if positive else I.END)
                self.add_relations(sugs[2], first, I.END if positive else I.START)
            # solved by transaction() right after (review 1119 perf3: one solve a tool action)
            return first

        before = len(self.created)
        try:
            first = self.transaction("Add sketch arc slot", body)
        except _UnsolvedSlot:
            # transaction() has aborted the document changes. Keep the
            # previous placements, and stay on width for the next pick.
            del self.created[before:]
            sk.solve()
            self.snapper.sketch_changed()
            self._failed_width = self.r
            self._preview()
            self.readout(d.position, self.width_warning)
            return
        self.select_new(range(first, first + len(pieces)))
        self.finish_or_continue()


def start_arc_slot(method=ARC_ENDS):
    gdoc, sketch = edited_sketch()
    tool = ArcSlotTool(gdoc, sketch, method)
    tool.begin()
    return tool


def start_three_point_arc_slot():
    return start_arc_slot(THREE_POINT)
