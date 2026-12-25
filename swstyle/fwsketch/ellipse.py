# SPDX-License-Identifier: LGPL-2.1-or-later
"""Ellipse and Partial Ellipse on stock FreeCAD (DrawSketchHandlerEllipse.h, ArcOfEllipse.h), as
SolidWorks sketches them:

Ellipse: the centre, a point setting the first axis (its length and angle), then a point setting
the second axis. Partial Ellipse: the centre, the first axis, a point setting the second axis and
the start of the arc, then the end of the arc (counter-clockwise from the start, the way the pointer
went). SolidWorks shows no axis lines: the axes are not exposed as construction lines. The centre
gets its automatic relations (Coincident to an origin or point picked)."""

import math

import FreeCAD as App
import Part
import Sketcher

from .vec import sub, length
from . import inference as I
from . import relations as R
from .toolbase import SketchTool, fmt_length, edited_sketch, toward, automatic_relations

FULL, PARTIAL = "full", "partial"
SNAP = "User parameter:BaseApp/Preferences/Mod/Sketcher/Snap"
# what a partial ellipse's start and end take from the point they are clicked on (as an arc's ends do)
END_TYPES = ("Coincident", "PointOnObject", "Symmetric", "MidpointOf")


def ends_join():
    """Snap/FwPartialEllipseEnds (off by default): the start and end of a partial ellipse join what they are
    clicked on, as in SolidWorks: Coincident on a point, On a line or curve, Midpoint on a line's middle."""
    try:
        return App.ParamGet(SNAP).GetBool("FwPartialEllipseEnds", False)
    except Exception:
        return False


GENERAL_GROUP = "User parameter:BaseApp/Preferences/Mod/Sketcher/General"


def axis_end_coincident():
    """SolidWorks: an axis click on an existing point makes that point Coincident with the axis' end
    point (sw-snap-02 t09: the major end on a line end lists Coincident Pt-Pt; the end stays at the
    axis end). Off by default: the point goes On the curve and may slide along it.
    Mod/Sketcher/General FwEllipseAxisEndCoincident."""
    try:
        return App.ParamGet(GENERAL_GROUP).GetBool("FwEllipseAxisEndCoincident", False)
    except Exception:
        return False


def lock_axis_end(sketch, geo, target, at=None):
    """Hold the end of ellipse geo's axis at what it was clicked on: a hidden helper line aligned to that axis
    (FreeCAD's internal major / minor diameter line) with an end tied to the target, listed as one row.
    target: (geo, pos) of an existing point (Coincident), or a Suggestion for a curve (On it) or a line's middle
    (Midpoint) with at, the clicked place. Returns the helper id, or None when the place is not at an axis end or
    the sketch would be over-defined (left as it was)."""
    from . import helpers as H
    C = Sketcher.Constraint
    e = sketch.Geometry[geo]
    if isinstance(target, R.Suggestion):
        kind, point = target.type, (target.geo, target.pos)
    else:
        kind, point = "Coincident", tuple(target)
    p = App.Vector(at[0], at[1], 0) if at is not None else sketch.getPoint(*point)
    tol = 1e-6 * (1.0 + e.MajorRadius + e.Center.Length)
    full = e.Ellipse if isinstance(e, Part.ArcOfEllipse) else e     # the axes are the full ellipse's
    ends = []
    for role, u in (("EllipseMajorDiameter", 0.0), ("EllipseMinorDiameter", math.pi / 2)):
        a, b = full.value(u), full.value(u + math.pi)
        for k, q in ((I.START, a), (I.END, b)):
            ends.append(((q - p).Length, role, a, b, k))
    dist, role, a, b, end = min(ends, key=lambda t: t[0])
    if dist > tol:
        return None
    n0 = len(sketch.Constraints)
    h = H.add_helper(sketch, Part.LineSegment(a, b), "ellaxis", 2)
    if kind == "Coincident":
        tie = C("Coincident", h, end, point[0], point[1])
    elif kind == "Symmetric":
        tie = C("Symmetric", point[0], I.START, point[0], I.END, h, end)
    else:
        tie = C("PointOnObject", h, end, point[0])
    sketch.addConstraint([C("InternalAlignment:" + role, h, geo), tie])
    if not H._clean(sketch):
        sketch.delGeometry(h)       # its relations go with it
        sketch.solve()
        return None
    names = {c.Name for c in sketch.Constraints}
    prefix = H.MIDLINE_GROUPS[0]    # one Coincident row (the helper itself is not named)
    k = 0
    while any(nm.startswith("%s%d_" % (prefix, k)) for nm in names):
        k += 1
    for j, i in enumerate(range(n0, len(sketch.Constraints))):
        try:
            sketch.renameConstraint(i, "%s%d_%d" % (prefix, k, j))
        except Exception:
            pass
    H._hide_relations(sketch, range(n0, len(sketch.Constraints)))
    return h


def ellipse_points(c, a, b, phi, u0=0.0, u1=2 * math.pi, n=64):
    cs, sn = math.cos(phi), math.sin(phi)
    pts = []
    for i in range(n + 1):
        u = u0 + (u1 - u0) * i / n
        x, y = a * math.cos(u), b * math.sin(u)
        pts.append((c[0] + x * cs - y * sn, c[1] + x * sn + y * cs))
    return pts


def param_of(c, phi, a, b, p):
    """The ellipse parameter of the point of the ellipse in the direction of p from the centre."""
    dx, dy = p[0] - c[0], p[1] - c[1]
    cs, sn = math.cos(phi), math.sin(phi)
    x, y = dx * cs + dy * sn, -dx * sn + dy * cs
    return math.atan2(y / b, x / a) if a > 0 and b > 0 else 0.0


def minor_of(c, phi, p):
    """The second half axis for a pointer p: its distance from the first axis' line (SolidWorks)."""
    dx, dy = p[0] - c[0], p[1] - c[1]
    return abs(-dx * math.sin(phi) + dy * math.cos(phi))


def minor_through(c, phi, a, p):
    """The second half axis with which the ellipse goes through p, or None (p is too near the first axis' end)."""
    dx, dy = p[0] - c[0], p[1] - c[1]
    cs, sn = math.cos(phi), math.sin(phi)
    x, y = dx * cs + dy * sn, -dx * sn + dy * cs
    if abs(x) > 0.98 * a or abs(y) < 1e-6 * (1.0 + a):
        return None
    return abs(y) / math.sqrt(1.0 - (x / a) ** 2)


class EllipseTool(SketchTool):
    def __init__(self, gdoc, sketch, method=FULL):
        super().__init__(gdoc, sketch)
        self.method = method
        self.reset()

    def icon_name(self):
        return "Sketcher_Pointer_Create_ArcOfEllipse" if self.method == PARTIAL else "Sketcher_Pointer_Create_EllipseByCenter"

    def title(self):
        return "Partial Ellipse" if self.method == PARTIAL else "Ellipse"

    def reset(self):
        super().reset()
        self.center = None
        self.a = self.b = 0.0
        self.phi = 0.0
        self.u0 = None
        self.u1 = None
        self.sweep = 0.0
        self.sug = [[], [], [], []]
        self.axis_sug = [[], []]        # what the ends of the two axes were clicked on, and where
        self.axis_at = [None, None]     # (FwEllipseAxisEndCoincident)
        self.end_at = [None, None]  # where the start and the end were clicked
        self.ends = [[], []]       # FwPartialEllipseEnds: the start's and the end's suggestions as points

    def on_move(self, p, px):
        if self.state == self.FIRST:
            self.snapper.set_reference(None)
            d = self.snap(p, px)
            self.preview([])
            self.readout(d.position, "")
            self.sug[0] = self.seek(d.position, (0.0, 0.0), R.VERTEX)
            return self.sug[0]
        c = self.center
        self.snapper.set_reference(c)
        if self.state == self.SECOND:
            d = self.snap(p, px, allow_angle=True)
            pos = d.position
            self.a = length(sub(pos, c))
            self.phi = math.atan2(pos[1] - c[1], pos[0] - c[0])
            end = (2 * c[0] - pos[0], 2 * c[1] - pos[1])
            self.preview([], construction=[[end, pos]], points=[c])
            self.readout(pos, "R = %s" % fmt_length(self.a))
            self.sug[1] = self.seek(pos, sub(pos, c), R.CURVE)
            # (the pointer shows only what _write will make)
            return self._axis_suggestions(0, pos) if axis_end_coincident() else self.sug[1]
        d = self.snap(p, px, allow_angle=False)
        pos = d.position
        if self.state == self.THIRD:
            self.b = max(minor_of(c, self.phi, pos), 1e-9)
            if self.method == PARTIAL:
                self.ends[0] = self._end_suggestions(pos)
                if self.ends[0]:
                    # the start joins what is under the pointer: the ellipse goes through it. Before, its start was
                    # beside it, and the relation pulled the line there, or the ellipse off its center
                    through = minor_through(c, self.phi, self.a, pos)
                    if through is None:
                        self.ends[0] = []
                    else:
                        self.b = through
                self.u0 = param_of(c, self.phi, self.a, self.b, pos)
                self.preview([ellipse_points(c, self.a, self.b, self.phi)], points=[c])
            else:
                self.preview([ellipse_points(c, self.a, self.b, self.phi)], points=[c])
            self.readout(pos, "R = %s  r = %s" % (fmt_length(self.a), fmt_length(self.b)))
            self.sug[2] = self.seek(pos, (0.0, 0.0), R.CURVE)
            if self.method == PARTIAL:
                self.end_at[0] = pos
                return self.ends[0] if ends_join() else self.sug[2]
            return self._axis_suggestions(1, pos) if axis_end_coincident() else self.sug[2]
        # partial: the end of the arc, the sweep follows the pointer the way it went round
        u = param_of(c, self.phi, self.a, self.b, pos)
        prev = self.u1 if self.u1 is not None else self.u0
        step = math.atan2(math.sin(u - prev), math.cos(u - prev))
        self.sweep = max(-2 * math.pi, min(2 * math.pi, self.sweep + step))
        self.u1 = u
        lo, hi = (self.u0, self.u0 + self.sweep) if self.sweep >= 0 else (self.u0 + self.sweep, self.u0)
        self.preview([ellipse_points(c, self.a, self.b, self.phi, lo, hi)], points=[c])
        self.readout(pos, "%.1f°" % abs(math.degrees(self.sweep)))
        self.sug[3] = self.seek(pos, (0.0, 0.0), R.CURVE)
        self.end_at[1] = pos
        # its end is in the direction of the pointer: joined only where the ellipse itself goes through that place
        self.ends[1] = self._end_suggestions(pos) if self._there(self._at(u), pos) else []
        return self.ends[1] if ends_join() else self.sug[3]

    def _axis_suggestions(self, k, pos):
        """What the end of axis k is clicked on, as a line's end there: a point, a line or curve, a line's middle.
        For the second axis only when the click is at its end (its length alone follows the pointer)."""
        if not axis_end_coincident():
            return []
        if k:
            n = (-math.sin(self.phi), math.cos(self.phi))
            rel = sub(pos, self.center)
            if abs(rel[0] * n[1] - rel[1] * n[0]) > 1e-6 * (1.0 + self.a):
                self.axis_sug[k] = []
                return []
        self.axis_at[k] = pos
        self.axis_sug[k] = [s for s in self.seek(pos, (0.0, 0.0), R.VERTEX) if s.type in END_TYPES]
        return self.axis_sug[k]

    def _at(self, u):
        return ellipse_points(self.center, self.a, self.b, self.phi, u, u, 1)[0]

    def _there(self, p, pos):
        return pos is not None and length(sub(p, pos)) <= 1e-4 * (1.0 + self.a)

    def _end_suggestions(self, pos):
        if not ends_join():
            return []
        return [s for s in self.seek(pos, (0.0, 0.0), R.VERTEX) if s.type in END_TYPES]

    # --- on-screen numeric input (fix65): the two half axes -----------------------------------
    def numeric_spec(self):
        cur = self.decision.position
        c = self.center
        if self.state == self.SECOND:
            return ("Radius 1",), lambda v: toward(c, cur, v[0]) if v[0] else None, ("a",)
        if self.state == self.THIRD:
            n = (-math.sin(self.phi), math.cos(self.phi))
            side = -1.0 if (cur[0] - c[0]) * n[0] + (cur[1] - c[1]) * n[1] < 0 else 1.0
            return ("Radius 2",), lambda v: (c[0] + n[0] * side * v[0], c[1] + n[1] * side * v[0]) if v[0] else None, ("b",)
        return None

    def _typed_values(self, place, values, keys=None):
        if keys == ("b",):
            from ..paramedit import _ellipse_size_error
            note = _ellipse_size_error(self.a, values[0] or 0.0)
            if note:
                from .toolbase import _retry_input
                _retry_input(self.numeric.edits[0], note)
                return
        super()._typed_values(place, values, keys)

    def typed_dimensions(self, geos, typed):
        """Keep the typed radii as driving lengths on hidden diameter lines.
        Add each alignment and size together so a rejected dimension cannot
        leave an unattached line or a redundant constraint behind."""
        from . import helpers as H
        from ..paramedit import _ellipse_members
        sk, owner = self.sketch, geos[0]
        curve = sk.Geometry[owner]
        el = curve.Ellipse if self.method == PARTIAL else curve
        if abs(el.MajorRadius - el.MinorRadius) < 1.e-9:
            return []
        swapped = self.b > self.a
        members = _ellipse_members(sk, owner)
        for key, role, u in (("b" if swapped else "a", "EllipseMajorDiameter", 0.0),
                             ("a" if swapped else "b", "EllipseMinorDiameter", math.pi / 2)):
            if key not in typed:
                continue
            axis = members.get(role)
            added = axis is None
            size = None
            try:
                if added:
                    line = Part.LineSegment(el.value(u), el.value(u + math.pi))
                    axis = H.add_helper(sk, line, "ellsize", 1)
                    alignment = sk.addConstraint(Sketcher.Constraint("InternalAlignment:" + role, axis, owner))
                    H._hide_relations(sk, [alignment])
                size = sk.addConstraint(Sketcher.Constraint("Distance", axis, 2.0 * typed[key]))
                if sk.solve() != 0:
                    raise ValueError("The axis is already constrained.")
            except Exception as error:
                if added and axis is not None:
                    sk.delGeometry(axis)
                elif size is not None:
                    sk.delConstraint(size)
                sk.solve()
                App.Console.PrintWarning("FreeCAD: ellipse dimension not added (%s)\n" % error)
        return []

    def on_click(self, d):
        if self.state == self.FIRST:
            self.center = d.position
            self.state = self.SECOND
            return
        if self.state == self.SECOND:
            if self.a <= 1e-9:
                return
            self.state = self.THIRD
            return
        if self.state == self.THIRD:
            from ..paramedit import _ellipse_size_error
            note = _ellipse_size_error(self.a, self.b)
            if note:
                from PySide import QtGui, QtWidgets
                QtWidgets.QToolTip.showText(QtGui.QCursor.pos(), note, self.viewport)
                return
        if self.state == self.THIRD and self.method == PARTIAL:
            self.sweep, self.u1 = 0.0, None
            self.state = 3
            return
        if self.method == PARTIAL and abs(self.sweep) < 1e-6:
            return
        self._write()

    def _write(self):
        c, a, b, phi = self.center, self.a, self.b, self.phi
        sugs = [list(s) for s in self.sug]
        end_at = list(self.end_at)
        axis_sug, axis_at = [list(s) for s in self.axis_sug], list(self.axis_at)
        ends = [list(e) for e in self.ends] if ends_join() else None
        method = self.method
        if b > a:
            # FreeCAD wants the major axis first: swap the axes, turn by 90 degrees
            a, b, phi = b, a, phi + math.pi / 2
            shift = -math.pi / 2
        else:
            shift = 0.0
        cs, sn = math.cos(phi), math.sin(phi)
        center = App.Vector(c[0], c[1], 0)
        major = App.Vector(c[0] + a * cs, c[1] + a * sn, 0)
        minor = App.Vector(c[0] - b * sn, c[1] + b * cs, 0)
        if method == PARTIAL:
            lo, hi = (self.u0, self.u0 + self.sweep) if self.sweep >= 0 else (self.u0 + self.sweep, self.u0)
            lo, hi = lo + shift, hi + shift

        def body():
            e = Part.Ellipse(major, minor, center)
            geo = self.add_geometry(Part.ArcOfEllipse(e, lo, hi) if method == PARTIAL else e)
            self.add_relations(sugs[0], geo, I.MID)
            # an axis or arc click on an existing point: the point lies on the new curve (SW Coincident)
            def on_point(k):
                return [s for s in sugs[k] if s.type in ("Coincident", "PointOnObject") and s.pos != I.NONE]
            ons = [R.Suggestion("PointOnObject", s.geo, s.pos) for k in (1, 2) for s in on_point(k)]
            n_axis, axis_ends = len(on_point(1)), axis_end_coincident()
            if axis_ends:
                ons, n_axis = ons[n_axis:] if method == PARTIAL else [], 0
            if method == PARTIAL:
                start = ons[n_axis:]
                ons = ons[:len(ons) - len(start)]
                first, last = (I.START, I.END) if self.sweep >= 0 else (I.END, I.START)
                if ends is not None:
                    # the start and the end join what they were clicked on: a point, a line, a line's middle
                    # (only where the ellipse's end really is there: the end is in the click's direction, not always
                    # at the click, and the solver would move the point or the curve to it)
                    for sug, pos, at in ((ends[0], first, end_at[0]), (ends[1], last, end_at[1])):
                        p = self.sketch.getPoint(geo, pos)
                        if self._there((p.x, p.y), at):
                            self.add_relations(sug, geo, pos)
                elif start:
                    self.add_relations([R.Suggestion("Coincident", s.geo, s.pos) for s in start], geo, first)
            if ons:
                self.add_relations(ons, geo, I.NONE)
            # an axis' click: its end is Coincident with the point, On the line or curve, or at the line's middle,
            # as a line's end would be there (FwEllipseAxisEndCoincident); a typed radius ends elsewhere: nothing
            for k in ((0, 1) if axis_ends and automatic_relations() else ()):
                for s in R.resolve_model(self.snapper, axis_sug[k] if method != PARTIAL or k == 0 else []):
                    lock_axis_end(self.sketch, geo, s, axis_at[k])
            self.sketch.solve()
            return geo

        self.transaction("Add sketch ellipse", body)
        self.finish_or_continue()

    def is_first_state(self):
        return self.state == self.FIRST


def start_ellipse(method=FULL):
    gdoc, sketch = edited_sketch()
    tool = EllipseTool(gdoc, sketch, method)
    tool.begin()
    return tool


def start_partial_ellipse():
    return start_ellipse(PARTIAL)
