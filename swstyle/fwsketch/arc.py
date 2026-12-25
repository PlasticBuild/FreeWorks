# SPDX-License-Identifier: LGPL-2.1-or-later
"""Centerpoint Arc and 3 Point Arc on stock FreeCAD (DrawSketchHandlerArc.h, Center and
ThreeRim), and Tangent Arc (the Line tool's arc from a picked end point).

Centerpoint: centre, start point, end point; the angle is read out and keeps the turning sense
the arc already has. 3 point: two end points, then a point the arc passes through. Tangent:
pick an end point of a line or arc, the arc leaves it tangentially (sideways: at 90 degrees)."""

import math

import FreeCAD as App
import Part
import Sketcher

from .vec import sub, length
from . import inference as I
from . import relations as R
from . import geom
from . import snap as S
from .toolbase import SketchTool, fmt_length, fmt_angle, edited_sketch, toward, automatic_relations
from .line import LineTool, ARC, TANGENT

CENTER, THREE_POINT = "center", "three_point"


class ArcTool(SketchTool):
    def __init__(self, gdoc, sketch, method=CENTER):
        super().__init__(gdoc, sketch)
        self.method = method
        self.reset()

    def icon_name(self):
        return "Sketcher_Pointer_Create_3PointArc" if self.method == THREE_POINT else "Sketcher_Pointer_Create_Arc"

    def title(self):
        return "3 Point Arc" if self.method == THREE_POINT else "Centerpoint Arc"

    def reset(self):
        super().reset()
        self.center = None
        self.first = None
        self.second = None
        self.radius = 0.0
        self.start_angle = 0.0
        self.arc_angle = 0.0
        self._last_sweep = 0.0
        self.arc = None            # (start, end) angles of the arc to add, counter-clockwise
        self.pos1 = self.pos2 = I.START
        self.sug = [[], [], []]
        self.tangent_end = None    # (end index, geo) when the 3 point arc snapped tangent to that curve
        self.preview_glyphs = []
        self.settled = None

    def on_move(self, p, px):
        self.settled = None
        if self.state == self.FIRST:
            self.snapper.set_reference(None)
            d = self.snap(p, px)
            self.preview([])
            self.readout(d.position, "")
            self.sug[0] = self.seek(d.position, (0.0, 0.0))
            return self.sug[0]
        if self.method == CENTER:
            return self._move_center(p, px)
        return self._move_three_point(p, px)

    def _move_center(self, p, px):
        self.snapper.set_reference(self.center)
        d = self.snap(p, px, allow_angle=True)
        pos = d.position
        if self.state == self.SECOND:
            self.first = pos
            self.start_angle = math.atan2(pos[1] - self.center[1], pos[0] - self.center[0])
            self.radius = length(sub(pos, self.center))
            if self.radius > 1e-9:
                self.preview([geom.circle_points(self.center, self.radius)], construction=[[self.center, pos]],
                             points=[self.center])
            else:
                self.preview([])
            seg = sub(pos, self.center)
            self.readout(pos, "%s, %s" % (fmt_length(self.radius),
                                          fmt_angle(math.degrees(math.atan2(seg[1], seg[0])) % 360.0)))
            self.sug[1] = _rim_relations(self.seek(pos, (0.0, 0.0)), self.center, pos, self.radius)
            return self.sug[1]
        self.second = pos
        self.arc_angle = geom.center_arc_pick(self.center, self.start_angle, pos, self._last_sweep)
        if not self.arc_angle:
            self.arc = None
            self.sug[2] = []
            self.preview([])
            self.readout(pos, "Pick a different end direction.")
            return []
        self._last_sweep = self.arc_angle
        cursor_angle = self.start_angle + self.arc_angle
        self.arc = geom.center_arc_range(self.start_angle, self.arc_angle)
        if self.radius > 1e-9 and abs(self.arc_angle) > 1e-9:
            a0 = self.arc[0]
            scale = 0.8
            legs = [[self.center, (self.center[0] + math.cos(self.start_angle) * scale * self.radius,
                                   self.center[1] + math.sin(self.start_angle) * scale * self.radius)],
                    [self.center, (self.center[0] + math.cos(cursor_angle) * scale * self.radius,
                                   self.center[1] + math.sin(cursor_angle) * scale * self.radius)]]
            self.preview([geom.arc_points(self.center, self.radius, a0, self.arc[1] - a0)], construction=legs,
                         points=[self.center])
        else:
            self.preview([])
        from .scene import sw_readouts
        if sw_readouts():
            self.readout(pos, "A = %s" % fmt_angle(abs(math.degrees(self.arc_angle))))
        else:
            self.readout(pos, fmt_angle(math.degrees(self.arc_angle)))
        # the end lies on the circle from the second click, along the pointer's direction: what the
        # pointer snapped to holds the end only when the end is there (within the snap distance), or
        # the click would pull the radius and drag what is already drawn (monkey "no jump" 11-19)
        end = (self.center[0] + math.cos(cursor_angle) * self.radius, self.center[1] + math.sin(cursor_angle) * self.radius)
        near = max(2.0 * self.snapper.pixel_size, 1e-6 * max(1.0, self.radius))
        found = self.seek(pos, (0.0, 0.0)) if length(sub(end, pos)) <= near else []
        self.sug[2] = self._settle_end(_rim_relations(found, self.center, pos, self.radius), end, pos, near)
        return self.sug[2]

    def _settle_end(self, found, end, pos, near):
        """The arc's end where what the pointer is on meets the arc: the click places it there, so that the solver
        has nothing to pull. On a curve it is the crossing with the arc's circle; on a point the arc gets the
        radius of that point, or a centre as far from it as from the start, whichever is free. Nothing is left
        of found when the end cannot be there without moving what is already drawn."""
        self.settled = None         # (centre, radius, angle of the end)
        holds = [s for s in found if s.type in R.HOLDS]
        if not holds:
            return found
        c, r = self.center, self.radius
        tiny = 1e-7 * (1.0 + r)
        if abs(length(sub(pos, c)) - r) <= tiny:
            at = pos
        elif len(found) == 1 and holds[0].type == "PointOnObject" and holds[0].pos == I.NONE \
                and not getattr(holds[0], "middle", False):
            g = self.snapper.geometry(holds[0].geo)
            around = Part.Circle(App.Vector(c[0], c[1], 0), App.Vector(0, 0, 1), r)
            at = None
            for x in I.intersections((I.GEO_UNDEF, around), (holds[0].geo, g)):
                if length(sub(x, end)) <= 2.0 * near and (at is None or length(sub(x, end)) < length(sub(at, end))):
                    at = x
            if at is None:
                return []
        else:
            at = pos
            if not any(s.type in R.HOLDS for s in self.sug[1]):
                r = length(sub(pos, c))
            elif not any(s.type in R.HOLDS for s in self.sug[0]):
                # the centre goes to the nearest place as far from the end as from the start
                a = self.first
                chord = sub(pos, a)
                n = length(chord)
                if n < 1e-7:
                    return []
                t = (chord[0] / n, chord[1] / n)
                mid = ((a[0] + pos[0]) / 2.0, (a[1] + pos[1]) / 2.0)
                off = (c[0] - mid[0]) * t[0] + (c[1] - mid[1]) * t[1]
                c = (c[0] - off * t[0], c[1] - off * t[1])
                r = length(sub(pos, c))
            else:
                return []
        self.settled = (c, r, math.atan2(at[1] - c[1], at[0] - c[0]))
        return found

    def _move_three_point(self, p, px):
        self.snapper.set_reference(self.first)
        d = self.snap(p, px, allow_angle=False)
        pos = d.position
        if self.state == self.SECOND:
            self.second = pos
            self.center = ((pos[0] + self.first[0]) / 2, (pos[1] + self.first[1]) / 2)
            self.radius = length(sub(pos, self.center))
            if self.radius > 1e-9:
                self.preview([[self.first, pos]])      # the chord, not a circle
            else:
                self.preview([])
            # SolidWorks: the chord while the end is placed, "L = 1.26"
            self.readout(pos, "L = %s" % fmt_length(length(sub(pos, self.first))))
            self.sug[1] = self.seek(pos, (0.0, 0.0))
            return self.sug[1]
        self.tangent_end = None
        self.preview_glyphs = []
        snapped = self._tangent_snap(pos, px)
        if snapped is not None:
            pos, self.tangent_end = snapped
            from .cursor import TANGENT as _T
            self.preview_glyphs = [_T]
        found = geom.three_point_arc(self.first, self.second, pos)
        if found is not None:
            self.center, self.radius, a0, a1, self.pos1, self.pos2 = found
            self.arc = (a0, a1)
            # Match the counter-clockwise endpoints stored by the sketch.
            self.start_angle, self.arc_angle = a0, a1 - a0
            self.preview([geom.arc_points(self.center, self.radius, a0, a1 - a0)])
            # SolidWorks: then the sweep and radius, "A = 90° R = 1.27"
            self.readout(pos, "A = %s R = %s" % (fmt_angle(abs(math.degrees(a1 - a0))), fmt_length(self.radius)))
        else:
            self.arc, self.arc_angle = None, 0.0
            self.center, self.radius = None, 0.0
            self.tangent_end, self.preview_glyphs = None, []
            self.sug[2] = []
            self.preview([])
            self.readout(pos, "Pick a point off the line.")
            return []
        self.sug[2] = self.seek(pos, (0.0, 0.0), R.CURVE)
        return self.sug[2]

    def _end_curve(self, k):
        """(geo, direction) of the sketch line or arc whose end point the arc's end k (0 first, 1 second)
        was clicked on, or None."""
        for sg in self.sug[k]:
            if sg.type != "Coincident" or sg.pos not in (I.START, I.END) or sg.geo is None or sg.geo < 0 \
                    or S.is_model_geo(sg.geo):
                continue
            g = self.snapper.geometry(sg.geo)
            if isinstance(g, Part.LineSegment):
                v = g.EndPoint - g.StartPoint
                return sg.geo, (v.x, v.y)
            if isinstance(g, Part.ArcOfCircle):
                e = g.StartPoint if sg.pos == I.START else g.EndPoint
                return sg.geo, (-(e.y - g.Center.y), e.x - g.Center.x)
        return None

    def _tangent_snap(self, pos, px):
        """FwThreePointArcTangent (SolidWorks' 3 Point Arc): an end placed on the end of a line or arc,
        the pointer near the one arc through both ends tangent to that curve snaps onto it, the
        Tangent glyph shows and the click adds Tangent. ((x, y) on that arc, (end index, geo)) or None."""
        if not three_point_tangent_on() or px <= 0.0:
            return None
        sp = self.snapper.p
        if not (sp.snap and sp.tangent):
            return None
        from .snap import all_suppressed
        if all_suppressed():
            return None
        best = None
        for k, (a, b) in enumerate(((self.first, self.second), (self.second, self.first))):
            found = self._end_curve(k)
            if found is None or a is None or b is None:
                continue
            geo, t = found
            n = length(t)
            if n < 1e-12:
                continue
            nx, ny = -t[1] / n, t[0] / n
            w = sub(b, a)
            dn = 2.0 * (nx * w[0] + ny * w[1])
            if abs(dn) < 1e-9 * max(1.0, length(w)):
                continue          # the other end lies on the tangent: no arc
            r = (w[0] * w[0] + w[1] * w[1]) / dn
            c = (a[0] + r * nx, a[1] + r * ny)
            to = sub(pos, c)
            m = length(to)
            if m < 1e-12:
                continue
            off = abs(m - abs(r)) / px
            if off <= sp.radius and (best is None or off < best[0]):
                on = (c[0] + to[0] * abs(r) / m, c[1] + to[1] * abs(r) / m)
                if min(length(sub(on, a)), length(sub(on, b))) > 2.0 * px:
                    best = (off, on, (k, geo))
        return None if best is None else (best[1], best[2])

    # --- on-screen numeric input (fix65) ---------------------------------------------------------
    def numeric_spec(self):
        cur = self.decision.position
        if self.method == CENTER and self.state == self.SECOND:
            return ("Radius",), lambda v: toward(self.center, cur, v[0]) if v[0] else None, ("radius",)
        if self.method == CENTER and self.state == self.THIRD:
            c, f = self.center, self.first
            sense = -1.0 if self.arc_angle < 0 else 1.0

            def place(v):
                if not v[0]:
                    return None
                t = sense * math.radians(v[0])
                dx, dy = f[0] - c[0], f[1] - c[1]
                self._typed_sweep = t
                return (c[0] + dx * math.cos(t) - dy * math.sin(t), c[1] + dx * math.sin(t) + dy * math.cos(t))
            return ("Angle",), place, ("angle",)
        if self.method == THREE_POINT and self.state == self.SECOND:
            return ("Length",), lambda v: toward(self.first, cur, v[0]) if v[0] else None, ("chord",)
        return None

    def _typed_values(self, place, values, keys=None):
        # OCC wraps a sweep past one turn but Sketcher keeps the full
        # driving value. Preserve the radius and let the user correct it.
        if keys == ("angle",):
            sweep = math.radians(values[0] or 0.0)
            if not 1.e-9 < abs(sweep) < math.tau:
                from .toolbase import _retry_input
                _retry_input(self.numeric.edits[0], "Enter a nonzero arc angle smaller than one full turn.")
                return
        super()._typed_values(place, values, keys)

    def after_typed_move(self, values):
        t = getattr(self, "_typed_sweep", None)
        self._typed_sweep = None
        if t is not None and self.method == CENTER and self.state == self.THIRD:
            self.settled = None
            self.arc_angle = t        # an angle typed past 180 degrees: the point alone cannot say
            self.arc = geom.center_arc_range(self.start_angle, t)

    def typed_dimensions(self, geos, typed):
        g = geos[0]
        out = []
        if "radius" in typed:
            out.append(Sketcher.Constraint("Radius", g, typed["radius"]))
        if "angle" in typed:
            out.append(Sketcher.Constraint("Angle", g, math.radians(abs(typed["angle"]))))
        if "chord" in typed:
            out.append(Sketcher.Constraint("Distance", g, I.START, g, I.END, typed["chord"]))
        return out

    def on_click(self, d):
        if self.state == self.FIRST:
            if self.method == CENTER:
                self.center = d.position
            else:
                self.first = d.position
            self.state = self.SECOND
            return
        if self.state == self.SECOND:
            if self.method == CENTER:
                if self.radius < 1e-9:
                    return
                self.first = d.position
            else:
                if length(sub(d.position, self.first)) <= 1e-9:
                    return
                self.second = d.position
            self.state = self.THIRD
            self.arc_angle = 0.0
            return
        if self.arc is None or self.radius < 1e-9 or abs(self.arc[1] - self.arc[0]) < 1e-9:
            return
        sugs = [list(s) for s in self.sug]
        if self.method != CENTER and self.tangent_end is not None:
            k, tgeo = self.tangent_end
            sugs[k].append(R.Suggestion("Tangent", tgeo))     # with the end's Coincident: one Tangent there
        center, radius, (a0, a1) = self.center, self.radius, self.arc
        if self.method == CENTER and self.settled is not None and self.sug[2] and automatic_relations():
            (center, radius, angle), start = self.settled, math.atan2(self.first[1] - self.settled[0][1],
                                                                      self.first[0] - self.settled[0][0])
            sweep = (angle - start) % math.tau if self.arc_angle > 0 else -((start - angle) % math.tau)
            if abs(sweep) > 1e-9:
                a0, a1 = geom.center_arc_range(start, sweep)
        if self.method == CENTER:
            positions = [I.MID, I.START if self.arc_angle > 0 else I.END, I.END if self.arc_angle > 0 else I.START]
        else:
            positions = [self.pos1, self.pos2, I.NONE]

        def body():
            circle = Part.Circle(App.Vector(center[0], center[1], 0), App.Vector(0, 0, 1), radius)
            geo = self.add_geometry(Part.ArcOfCircle(circle, a0, a1))     # For construction on the page
            for s, pos in zip(sugs, positions):
                self.add_relations(s, geo, pos)
            # solved by transaction() right after (review 1119 perf3: one solve a tool action)
            return geo

        self.transaction("Add sketch arc", body)
        self.finish_or_continue()


class TangentArcTool(LineTool):
    """SolidWorks' Tangent Arc: the first click must land on an end point of a line or arc; the
    arc leaves it tangentially, or at 90 degrees when the pointer leaves sideways. After one arc
    the tool waits for the next end point."""

    STARTS_ON_END = True     # its own start join stays under Ctrl (line.py, FwCtrlSuppressesAllRelations)

    def icon_name(self):
        return "Sketcher_Pointer_Create_Arc"

    def title(self):
        return "Tangent Arc"

    def on_click(self, d):
        if self.state == self.FIRST:
            if self.snapper.ctrl_vertex(d):
                self.sug1 = [R.Suggestion("Coincident", d.geo, d.pos)]
            self._first_click(d)
            if curve_ends_on() and (self.previous_curve == -1 or self._is_axis(self.previous_curve)):
                self._curve_first_click()
            if self.previous_curve == -1:
                self.reset()  # not an end point: nothing to leave from
                return
            cands = self._corner_candidates()
            # a corner (a rectangle's): every line or arc ending there is a candidate; the pointer
            # picks the one it continues (tester SK7-03: the arc took the side it could not leave)
            self._cands = cands if len(cands) > 1 else []
            if self._cands:
                keys = set(self._cands)
                self.sug1 = [s for s in self.sug1 if not (s.type == "Coincident" and (s.geo, s.pos) in keys)]
            self.segment, self.transition = ARC, TANGENT
            self._intent_pending = True
            self._inside = False
            self._press_at = self.pointer()[0]     # moves seen from here on show the way out
            return
        if self.state == self.SECOND and getattr(self, "_cands", None) and not self._arc_ok():
            self._try_other_candidates()
            d = self.decision or d
        super().on_click(d)
        if self.state == self.SECOND and self.previous_curve != -1 and self.sketch.GeometryCount - 1 >= self.first_curve:
            self._end_chain()

    def _is_axis(self, geo):
        """The entity is the axis or focus line of an ellipse or another conic: a partial ellipse that ends on
        its axis is what the click means there, not the axis (the arc left the axis at 90 degrees)."""
        return any(c.Type == "InternalAlignment" and c.First == geo for c in self.sketch.Constraints)

    def _curve_first_click(self):
        """FwTangentArcCurveEnds: the click took the end of a spline or of an elliptical, parabolic or
        hyperbolic arc (SolidWorks' Tangent Arc leaves any sketch curve's end); the arc leaves it."""
        for sg in list(self.sug1):
            if sg.type != "Coincident" or sg.pos not in (I.START, I.END) or sg.geo is None or sg.geo < 0 \
                    or S.is_model_geo(sg.geo):
                continue
            if isinstance(self.snapper.geometry(sg.geo), _CURVES):
                self.previous_curve, self.previous_pos = sg.geo, sg.pos
                self._update_transition_data()
                self.sug1.remove(sg)
                return
        # the click took another point where such a curve also ends (the origin wins the tie)
        if self.start is None:
            return
        here = App.Vector(self.start[0], self.start[1], 0)
        tol = max(1e-6, 1e-7 * max(1.0, here.Length))
        for g, geo in enumerate(self.sketch.Geometry):
            if not isinstance(geo, _CURVES) or self.sketch.getConstruction(g):
                continue
            for pos in (I.START, I.END):
                if (self.sketch.getPoint(g, pos) - here).Length < tol:
                    self.previous_curve, self.previous_pos = g, pos
                    self._update_transition_data()
                    return

    def _update_transition_data(self):
        g = self.snapper.geometry(self.previous_curve)
        if isinstance(g, _CURVES) and curve_ends_on():
            found = curve_end(g, self.previous_pos)
            if found is not None:
                self.start, self.dir_vec = found
            return
        super()._update_transition_data()

    def _corner_candidates(self):
        """Every (geo, end) of a line or arc at the start point, the one the click took first."""
        out = [(self.previous_curve, self.previous_pos)]
        here = App.Vector(self.start[0], self.start[1], 0)
        tol = max(1e-6, 1e-7 * max(1.0, here.Length))
        for g, geo in enumerate(self.sketch.Geometry):
            if not isinstance(geo, (Part.LineSegment, Part.ArcOfCircle)) or self.sketch.getConstruction(g):
                continue
            for pos in (I.START, I.END):
                if (g, pos) not in out and (self.sketch.getPoint(g, pos) - here).Length < tol:
                    out.append((g, pos))
        return out

    def _use(self, cand):
        self.previous_curve, self.previous_pos = cand
        self._update_transition_data()

    def _arc_ok(self):
        a = self.arc
        return a is not None and math.isfinite(a[1]) and abs(a[1]) > 1e-9

    def _try_other_candidates(self):
        """The arc came out straight (its end on the tangent): leave from another curve at the corner."""
        keep = (self.previous_curve, self.previous_pos, self.transition)
        p, px = self.pointer()
        if p is None:
            return
        # first the other curves with the pointer's intent zone, then any curve plain tangent
        # (from a rectangle corner straight up to the next corner: the semicircle off the side
        # it continues, as SolidWorks draws it)
        tries = [(c, None) for c in self._cands if c != keep[:2]]
        tries += [(c, TANGENT) for c in self._cands]
        for cand, mode in tries:
            self._use(cand)
            self.transition = mode or geom.arc_transition_for(self.dir_vec, sub(p, self.start))
            self.on_move(p, px)
            if self._arc_ok():
                return
        self.previous_curve, self.previous_pos = keep[:2]
        self._update_transition_data()
        self.transition = keep[2]
        self.on_move(p, px)

    INTENT_PIXELS = 14.0        # leaving this circle round the start point picks the arc (intent zones)
    RETURN_PIXELS = 6.0         # back inside this circle: the next exit picks again (SolidWorks)
    JUMP_PIXELS = 42.0          # a first sample past this, with none in between, shows no intent

    def on_move(self, p, px):
        if self.state == self.SECOND and self.start is not None and px > 0.0:
            far = length(sub(p, self.start)) / px
            if not getattr(self, "_intent_pending", False) and far < self.RETURN_PIXELS:
                # SolidWorks: back on the end point, the next way out picks tangent or normal again
                self._intent_pending = True
                self._inside = True
            elif getattr(self, "_intent_pending", False) and far <= self.INTENT_PIXELS:
                at = getattr(self, "_press_at", None)
                if at is None or length(sub(p, at)) > px:
                    self._inside = True     # a move seen near the start point (not the click's own)
        if self.state == self.SECOND and getattr(self, "_intent_pending", False) and self.start is not None:
            away = sub(p, self.start)
            if length(away) > self.INTENT_PIXELS * px:
                # the pointer jumped straight out with no move seen near the start point (scripted
                # input, or a move the view never reported): it showed no way out, so the arc stays
                # what the tool is named for, tangent (PC 26.3 / 1.1.4 check, 12-03)
                jumped = not getattr(self, "_inside", False) and length(away) > self.JUMP_PIXELS * px
                if getattr(self, "_cands", None):
                    n = length(away)
                    best = None
                    for cand in self._cands:
                        self._use(cand)
                        along = (self.dir_vec[0] * away[0] + self.dir_vec[1] * away[1]) / n
                        if best is None or along > best[0]:
                            best = (along, cand)
                    self._use(best[1])
                self.transition = TANGENT if jumped else geom.arc_transition_for(self.dir_vec, away)
                self._intent_pending = False
                self._inside = False
        return super().on_move(p, px)

    def _auto_transition(self, pos, px):
        pass  # the arc stays an arc

    def on_key(self, key):
        return False


def three_point_tangent_on():
    """Snap FwThreePointArcTangent (default off): 3 Point Arc snaps tangent to the line or arc its end
    point was placed on, and adds Tangent there (SolidWorks)."""
    from .toolbase import param_bool
    return param_bool(S.SNAP_GROUP, "FwThreePointArcTangent", False)


_CURVES = (Part.BSplineCurve, Part.ArcOfEllipse, Part.ArcOfParabola, Part.ArcOfHyperbola)


def curve_ends_on():
    """Sketcher/General FwTangentArcCurveEnds (default on): Tangent Arc also starts from the end of a
    spline or an elliptical, parabolic or hyperbolic arc, tangent to it (SolidWorks)."""
    from .toolbase import param_bool, GENERAL_GROUP
    return param_bool(GENERAL_GROUP, "FwTangentArcCurveEnds", False)


def curve_end(g, pos):
    """((x, y) end point, unit direction leaving the curve there) of the START or END of a spline or
    conic arc, or None."""
    try:
        u = g.FirstParameter if pos == I.START else g.LastParameter
        p, t = g.value(u), g.tangent(u)[0]
    except Exception:
        return None
    d = (-t.x, -t.y) if pos == I.START else (t.x, t.y)
    n = math.hypot(d[0], d[1])
    if n < 1e-12:
        return None
    return (p.x, p.y), (d[0] / n, d[1] / n)


def start_arc(method=CENTER):
    gdoc, sketch = edited_sketch()
    tool = ArcTool(gdoc, sketch, method)
    tool.begin()
    return tool


def start_three_point_arc():
    return start_arc(THREE_POINT)


def start_tangent_arc():
    gdoc, sketch = edited_sketch()
    tool = TangentArcTool(gdoc, sketch)
    tool.begin()
    return tool


def _rim_relations(suggestions, center, pos, radius):
    """A radial guide sets the initial angle only. Keep actual picks on existing geometry."""
    if center is None or pos is None:
        return suggestions
    tol = 1e-9 * max(1.0, radius)
    if abs(pos[1] - center[1]) <= tol:
        axis = I.H_AXIS
    elif abs(pos[0] - center[0]) <= tol:
        axis = I.V_AXIS
    else:
        return suggestions
    return [s for s in suggestions
            if not (s.type == "PointOnObject" and s.geo == axis)
            and not (s.type in ("Horizontal", "Vertical") and s.geo == I.GEO_UNDEF)]
