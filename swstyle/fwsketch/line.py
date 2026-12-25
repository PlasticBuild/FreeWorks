# SPDX-License-Identifier: LGPL-2.1-or-later
"""The FreeWorks Line tool on stock FreeCAD: FreeCAD's polyline as SolidWorks draws lines
(DrawSketchHandlerLineSet.h with patches 02, 05, 08, 18).

- Click, click, click chains segments; each gets its automatic relations (relations.py).
- Back over the last end point and away again: the next segment becomes an arc, tangent when
  leaving along the last segment, at 90 degrees when leaving sideways; back and away once more
  gives a line again. A while placing a segment switches line/arc; M cycles FreeCAD's modes.
- A second click on the same point ends the chain. A segment that comes back to the chain's first
  point, or to a point joined to it through the sketch, closes a profile and ends the tool.
- Press, drag, release draws one line and the chain ends there.
- Shift snaps a free line's length and an arc's angle to 45 degree steps.
- An automatic relation the solver would reject is left out with a note (relations.note_skipped).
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
import Part
import Sketcher

from PySide import QtCore

from .vec import sub, add, mul, length, unit
from . import inference as I
from . import relations as R
from . import geom
from . import holdstill
from . import topology
from .snap import NORMAL_POINT, ANGLE_STEP, AXIS_ALIGN, PARALLEL, PERPENDICULAR
from . import snap as _S
from .toolbase import SketchTool, continuous_mode, fmt_length, fmt_angle, edited_sketch, param_bool, GENERAL_GROUP

SNAP_GROUP = "User parameter:BaseApp/Preferences/Mod/Sketcher/Snap"
TOOL_PARAMS = "User parameter:BaseApp/Preferences/Mod/FreeWorks/SketchTools"   # the Insert Line page's


def _snap_angle(seg, incoming, prefs, winner):
    """RO-1 measures from the ray back to the last vertex, initially left.

    Only annotate a direction snap that lies on a step in that frame.
    A screen-level line after a slanted one need not be on such a step.
    """
    if winner not in (ANGLE_STEP, AXIS_ALIGN, PARALLEL, PERPENDICULAR):
        return None
    step = prefs.angle
    if not prefs.guides.angles or not math.isfinite(step) or step <= 1e-9:
        return None
    x, y = incoming
    dx, dy = seg
    angle = math.atan2(abs(x * dy - y * dx), -(x * dx + y * dy))
    nearest = round(angle / step) * step
    if abs(angle - nearest) <= 1e-6:
        return math.degrees(nearest)
    return None


def _angle_winner(d):
    """The winner _snap_angle judges by. With FwAxisShowsAsAlignment (default on) an end placed on the
    sketch's X/Y axis, or level/plumb with a point, counts as a direction snap: SolidWorks has no axis
    lines and shows "length, angle" there (shot 32 along the X axis, shot 35 plumb over the origin).
    _snap_angle still shows an angle only when the segment lies exactly on an angle step."""
    w = d.winner
    try:
        if _S.axis_shows_as_alignment():
            if w in (_S.AXIS, _S.AXIS_GRID, _S.AXIS_ALIGN_GRID, _S.ALIGNMENT, _S.EXTENSION) \
                    or (w == _S.SKETCH_CURVE and d.geo in (I.H_AXIS, I.V_AXIS)):
                return AXIS_ALIGN
    except Exception as _fw_err:
        _fw_log("fwsketch/line.py:_angle_winner", _fw_err)
    return w


def orientation():
    """The Insert Line page's Orientation for new lines: None (As sketched), else (name, unit direction,
    angle in radians). SolidWorks holds the line being drawn to it, not only the line made."""
    try:
        p = App.ParamGet(TOOL_PARAMS)
        name = p.GetString("LineOrientation", "As sketched")
        degrees = p.GetFloat("LineAngle", 0.0)
    except Exception:
        return None
    if name == "Horizontal":
        return name, (1.0, 0.0), 0.0
    if name == "Vertical":
        return name, (0.0, 1.0), math.pi / 2
    if name == "Angle":
        a = math.radians(degrees)
        return name, (math.cos(a), math.sin(a)), a
    return None


def _perp_label_length_only():
    """Mod/Sketcher/Snap FwPerpLabelLengthOnly (default on): no angle in the pointer label while a line
    snaps perpendicular to the segment it leaves, as SOLIDWORKS."""
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/Sketcher/Snap").GetBool(
            "FwPerpLabelLengthOnly", True)
    except Exception:
        return True


def fixed_length():
    """The Insert Line page's Parameters > Length (SolidWorks: with Horizontal, Vertical or Angle,
    a length set there makes every line that long); 0 when none is set."""
    try:
        return max(0.0, App.ParamGet(TOOL_PARAMS).GetFloat("LineLength", 0.0))
    except Exception:
        return 0.0


def infinite():
    """The Insert Line page's Infinite length (SolidWorks): each line runs on far past its two clicks
    and the tool starts a new line, not a chain."""
    try:
        return App.ParamGet(TOOL_PARAMS).GetBool("LineInfinite", False)
    except Exception:
        return False


INFINITE_REACH = 5000.0     # mm past each click: FreeCAD's sketch has no endless line


LINE, ARC = "line", "arc"
FREE, TANGENT, PERP_L, PERP_R = "free", "tangent", "perpendicular_l", "perpendicular_r"
HOTSPOT_PIXELS, LEAVE_PIXELS = 6.0, 14.0



def _level_too(sk, geo, degrees=1.0):
    """SolidWorks: a line leaving an arc's end along its tangent that is also level or plumb (the
    yellow inference shows both) gets Horizontal or Vertical as well as Tangent; left out when the
    sketch already makes it so (redundant) or it would clash."""
    seg = sk.Geometry[geo]
    d = seg.EndPoint - seg.StartPoint
    if d.Length < 1e-9:
        return
    ang = abs(math.degrees(math.atan2(d.y, d.x))) % 180.0
    kind = "Horizontal" if min(ang, 180.0 - ang) <= degrees else "Vertical" if abs(ang - 90.0) <= degrees else None
    if kind is None:
        return
    k = sk.ConstraintCount
    before = set(holdstill._spare(sk))
    sk.addConstraint([Sketcher.Constraint(kind, geo)])     # a list: no solve and redraw of its own (review 1119 perf3)
    sk.solve()
    if set(holdstill._spare(sk)) - before:      # FreeCAD can name an older relation of the group instead of this one
        sk.delConstraint(k)
        sk.solve()


def _quadrant_tangent_glyph_on():
    """Mod/Sketcher/Snap FwQuadrantTangentGlyph (default on): the Tangent glyph of a level or plumb
    line leaving a circle along it. Off = the old glyphs."""
    return param_bool("User parameter:BaseApp/Preferences/Mod/Sketcher/Snap", "FwQuadrantTangentGlyph", True)

class LineTool(SketchTool):
    LINE, ARC = LINE, ARC   # so swstyle.rcmenus can test tool.segment == tool.ARC

    def __init__(self, gdoc, sketch, construction=False):
        self.numeric = None  # the on-screen length box while it is open
        self.menu = None
        super().__init__(gdoc, sketch, construction)
        self.reset()

    def end(self):
        self._close_numeric_input()
        if self.menu is not None:
            try:
                self.menu.close()
            except RuntimeError as _fw_err:
                _fw_log("fwsketch/line.py:126", _fw_err)
            self.menu = None
        super().end()

    def icon_name(self):
        return "Sketcher_Pointer_Create_Lineset"

    def title(self):
        return "Line"

    def reset(self):
        super().reset()
        self.segment = LINE
        self.transition = FREE
        self.snap45 = False
        self.suppress_transition = False
        self.preview_glyphs = []
        self._first_axis = None
        self._chain_token = object()    # a new chain can start at the same coordinates after Undo
        self.start = None               # the segment's start (EditCurve[0])
        self.end_point = None                 # its end as last drawn
        self.first_curve = -1
        self.first_pos = I.NONE
        self.previous_curve = -1
        self.previous_pos = I.NONE
        self.dir_vec = (1.0, 0.0)
        self.sug1, self.virtual_sug1, self.sug2 = [], [], []
        self.first_segment = True
        self.ends_chain = False
        self.transition_away = False
        self.transition_armed = False
        self.arc = None                 # (center, radius, start_angle, end_angle, arc_angle)
        self.typed_length = 0.0
        self.typed_entry = False
        self._close_numeric_input()

    # --- moves -----------------------------------------------------------------------------
    def on_move(self, p, px):
        self.preview_alignments = self.preview_glyphs_after = ()
        if self.state == self.FIRST:
            self.snapper.set_reference(None)
            self.preview_glyphs = []
            d = self.snap(p, px)
            self.readout(d.position, "")
            self.preview([])
            self.sug1 = self.seek(d.position, (0.0, 0.0))
            return self.sug1
        free_line = self.segment == LINE and self.transition == FREE
        self.snapper.set_reference(self.start)
        self.snapper.mirror_midpoint = free_line
        d = self.snap(p, px, allow_angle=free_line)
        pos = d.position
        if self.previous_curve != -1:
            self._auto_transition(pos, px)
        if self.segment == LINE and getattr(self, "free_after_arc", False) and self.transition in (FREE, TANGENT):
            # the tangent inference off the arc just drawn: near its tangent the line runs along it
            # and gets Tangent (SolidWorks' glyph); elsewhere it is free
            self.transition = TANGENT if self._near_arc_tangent(p, px) else FREE
        point_on_tangent = False
        if self.segment == LINE and getattr(self, "free_after_arc", False) and self.transition == TANGENT \
                and getattr(d, "winner", None) in _POINT_WINNERS:
            # SolidWorks: a point under the pointer wins over the tangent inference off the arc. On
            # the tangent the line ends on it with both glyphs (Tangent and Coincident: a profile
            # closes); off it the line goes to the point, free
            try:
                t = unit(self.dir_vec)
                rel = sub(pos, self.start)
                point_on_tangent = abs(rel[0] * t[1] - rel[1] * t[0]) <= 0.5 * px and rel[0] * t[0] + rel[1] * t[1] > 0.0
            except Exception:
                point_on_tangent = False
            if not point_on_tangent:
                self.transition = FREE
        self.suppress_transition = False
        self.preview_glyphs = []
        on_curve = False
        if self.segment == LINE:
            if self.transition in (TANGENT, PERP_L, PERP_R) and self.previous_curve != -1:
                # leaving an arc along its tangent (or square to it): SolidWorks shows that glyph
                from .cursor import TANGENT as _T, PERPENDICULAR as _P
                self.preview_glyphs = [_T if self.transition == TANGENT else _P]
            if self.transition == TANGENT:
                self.end_point, self.suppress_transition = geom.line_end_tangent(self.start, pos, self.dir_vec)
                if self.suppress_transition:
                    self.preview_glyphs = []        # no Tangent will be added: no glyph
                elif point_on_tangent:
                    self.end_point = pos
                elif self._tangent_meets_curve(d, px):
                    self.end_point, on_curve = d.position, True
            elif self.transition in (PERP_L, PERP_R):
                self.end_point = geom.project_along(self.start, pos, (-self.dir_vec[1], self.dir_vec[0]))
            else:
                self.end_point = pos
                fixed = orientation() if not self.typed_entry else None
                if fixed is not None:
                    dv = fixed[1]
                    t = (pos[0] - self.start[0]) * dv[0] + (pos[1] - self.start[1]) * dv[1]
                    if fixed_length() > 0:
                        t = fixed_length() if t >= 0 else -fixed_length()
                    self.end_point = (self.start[0] + dv[0] * t, self.start[1] + dv[1] * t)
            self.preview([[self.start, self.end_point]])
            seg = sub(self.end_point, self.start)
            n = length(seg)
            label = fmt_length(n)
            if n > 0 and free_line and self.transition == FREE and fixed is None and not self.typed_entry:
                incoming = self.dir_vec
                if self.first_segment and self.previous_curve < 0 and _S.axis_shows_as_alignment():
                    # sketchaxis r3: a first line not leaving a sketch entity (free, or from the origin / an axis)
                    # is measured in SolidWorks' fixed frame: drawn left reads 0 deg (shot 32), drawn right
                    # 180 deg (SW 2024 read snap-gui-04 (1)), straight up 90. Starting on the origin used the
                    # X axis's own direction, which turned a leftward line into 180 deg.
                    incoming = (1.0, 0.0)
                angle = _snap_angle(seg, incoming, self.snapper.p, _angle_winner(d))
                if angle is not None:
                    label += ", " + fmt_angle(angle)
                    if d.winner == ANGLE_STEP:
                        self.preview_alignments = (ANGLE_STEP,)
            self.readout(self.end_point, label)
            if self.transition == FREE and orientation() is not None and not self.typed_entry:
                # held to the page's orientation: only the end's relations, when the pointer is on it
                on_end = length(sub(pos, self.end_point)) < 1e-7
                self.sug2 = [s for s in self.seek(self.end_point, (0.0, 0.0)) if on_end] if on_end else []
            elif self.transition == FREE:
                self.sug2 = self.seek(pos, sub(pos, self.start))
                # R1: a radial line end lies on the rim and the circle center
                # lies on the line. Quadrants retain their separate H/V rules.
                if (d.winner == NORMAL_POINT and d.geo >= 0
                        and isinstance(self.snapper.geometry(d.geo), Part.Circle)):
                    self.sug2 = [R.Suggestion("CenterOnLine", d.geo, I.MID)
                                 if s.type == "Perpendicular" and s.geo == d.geo else s
                                 for s in self.sug2]
                shown = self._click_adds()
                if label != fmt_length(n) and _perp_label_length_only() and any(
                        s.type == "Perpendicular" and s.geo == self.previous_curve and s.geo >= 0 for s in self.sug2):
                    # SOLIDWORKS 2024 (read 04b): while the Perpendicular glyph shows, the label is the
                    # length alone
                    self.readout(self.end_point, fmt_length(n))
                return shown
            elif point_on_tangent and not self.suppress_transition:
                self.sug2 = [s for s in self.seek(pos, (0.0, 0.0)) if s.type == "Coincident"]
            elif on_curve:
                self.sug2 = [s for s in self.seek(self.end_point, (0.0, 0.0)) if s.type == "PointOnObject"]
            else:
                self.sug2 = []
            return self.sug2
        # an arc leaving the previous segment
        self.snap45 = S_shift_held()
        tangent = geom.transition_tangent(self.dir_vec, self.transition)
        pos = self._arc_angle_snap(d, tangent)
        self.arc = geom.tangent_arc(self.start, tangent, pos, self.snap45)
        self.end_point = pos
        if self.arc is None:
            self.preview([[self.start, pos]])
            self.readout(pos, "Pick another endpoint or release Shift." if self.snap45 else "")
            self.sug2 = []
            return []
        else:
            center, radius, a0, a1, arc_angle = self.arc
            # SolidWorks: the radius to both ends shown while the arc is placed, and the arc's own
            # relation to the segment it leaves (Tangent, or Perpendicular sideways) beside the pointer
            pts = geom.arc_points(center, radius, a0, arc_angle)
            self.preview([pts], construction=[[center, pts[0]], [center, pts[-1]]])
            from .cursor import TANGENT as _T, PERPENDICULAR as _P
            self.preview_glyphs = [_T] if self.transition == TANGENT else [_P] if self.transition in (PERP_L, PERP_R) else []
            if getattr(self, "STARTS_ON_END", False) and param_bool(SNAP_GROUP, "FwTangentArcNoGlyph", True):
                # SolidWorks 2024 (T1 read 6): the Tangent Arc tool shows "A = .. R = .." and no glyph beside the
                # pointer (the Line tool's arc leaving a segment keeps its own). Mod/Sketcher/Snap FwTangentArcNoGlyph
                self.preview_glyphs = []
            self.readout(pos, "A = %s R = %s" % (fmt_angle(abs(math.degrees(arc_angle))), fmt_length(abs(radius))))
            # Shift can round the sweep away from the object under the
            # pointer. Do not attach that object to the displaced endpoint.
            if self.snap45 and length(sub(pts[-1], pos)) > 1e-7:
                from .snap import Decision
                self.end_point = pts[-1]
                self.decision = Decision(self.end_point)
                self.sug2 = []
                return []
        self.sug2 = self.seek(pos, (0.0, 0.0))
        return self.sug2

    def _arc_angle_snap(self, d, tangent):
        """The Angle snap (Options > Relations/Snaps, 45 degrees) for the sweep of an arc that leaves the previous
        segment: SolidWorks 2024 stops at exactly "A = 90 deg" with the Angle symbol (snap reads 02 G10 and G11,
        03 case 8) and shows neither at 67.16 degrees (T1 read 6). Moves d, the end under the pointer, and
        returns its place. A point or curve under the pointer comes first; on a dotted line or an axis the end
        stays on it. Switch: Mod/Sketcher/Snap FwArcAngleSnap."""
        try:
            p, snapper = self.snapper.p, self.snapper
            if self.snap45 or self.typed_entry or not p.guides.angles or not param_bool(SNAP_GROUP, "FwArcAngleSnap", True):
                return d.position
            along = None
            if d.winner in (_S.AXIS, _S.SKETCH_CURVE) and d.geo in (I.H_AXIS, I.V_AXIS):
                along = (1.0, 0.0) if d.geo == I.H_AXIS else (0.0, 1.0)
            elif d.winner == _S.ALIGNMENT and not snapper.last_guides.crossing and len(d.aligned_points) == 1:
                along = (1.0, 0.0) if d.aligned_points[0][2] else (0.0, 1.0)
            elif d.winner != _S.FREE:
                return d.position
            if snapper.gauge.length(sub(d.position, self.start)) < p.min_direction_pixels * snapper.pixel_size:
                return d.position
            at = geom.sweep_step_point(self.start, tangent, d.position, p.angle, p.band_angle, along,
                                       p.radius * snapper.pixel_size)
            if at is not None:
                d.position = at
                self.preview_alignments = (ANGLE_STEP,)
        except Exception as _fw_err:
            _fw_log("fwsketch/line.py:_arc_angle_snap", _fw_err)
        return d.position

    def _click_adds(self):
        """The suggestions as the click will add them (relations.line_relations), for the symbols beside the
        pointer: the Tangent of a line drawn along a circle from its quadrant (SolidWorks snap-gui-02 G14: beside
        the Horizontal one) or from one circle to another, and no Horizontal where the ends hold the line level
        already. The preview follows. Switch: Mod/Sketcher/Snap FwQuadrantTangentGlyph."""
        try:
            from .toolbase import automatic_relations
            if not _quadrant_tangent_glyph_on() or length(sub(self.end_point, self.start)) < 1e-7 \
                    or not automatic_relations():
                return self.sug2
            first = self.sug1 if self.sug1 else self.virtual_sug1
            sug1, sug2 = list(first), list(self.sug2)
            start, end, stands_for = R.line_relations(self.sketch, self.snapper.geometry, sug1, sug2, self.start, self.end_point,
                                                      virtual_start=not self.sug1, quiet=True)
            if stands_for is not None:
                sug2.append(stands_for)
            if any(s.type == "Tangent" for s in sug1) and not any(s.type == "Tangent" for s in first):
                from .cursor import TANGENT as _T
                if _T not in self.preview_glyphs:
                    self.preview_glyphs_after = (_T,)       # G14: Horizontal, then Tangent
            if (start, end) != (self.start, self.end_point):
                self.preview([[start, end]])
            return sug2
        except Exception as _fw_err:
            _fw_log("line.py: symbols of the click", _fw_err)
            return self.sug2

    TANGENT_PIXELS = 8.0

    def _tangent_meets_curve(self, d, px):
        """The pointer is on a line or circle (or an axis) near where the tangent line meets it: the
        decision moves to that crossing (snap review 11-19, bench T1). True when it did."""
        from . import snap as S
        if getattr(d, "winner", None) != S.SKETCH_CURVE or d.geo == I.GEO_UNDEF or not px > 0.0:
            return False
        entry = (d.geo, None if d.geo in (I.H_AXIS, I.V_AXIS) else self.snapper.geometry(d.geo))
        if entry[1] is None and d.geo not in (I.H_AXIS, I.V_AXIS):
            return False
        best, found = self.snapper.p.radius * px, None
        t = unit(self.dir_vec)
        for x in I.intersect_line(self.start, t, entry):
            rel = sub(x, self.start)
            if rel[0] * t[0] + rel[1] * t[1] <= 0.0:
                continue
            dd = length(sub(x, d.position))
            if dd <= best:
                best, found = dd, x
        if found is None:
            return False
        d.position = found
        return True

    def _near_arc_tangent(self, pos, px):
        from .snap import inference_suppressed
        if px <= 0.0 or self.typed_entry or orientation() is not None or inference_suppressed():
            return False
        try:
            t = unit(self.dir_vec)
        except Exception:
            return False
        rel = sub(pos, self.start)
        along = rel[0] * t[0] + rel[1] * t[1]
        across = abs(rel[0] * t[1] - rel[1] * t[0])
        return along > 2.0 * self.TANGENT_PIXELS * px and across <= self.TANGENT_PIXELS * px

    def _auto_transition(self, pos, px):
        if px <= 0.0:
            return
        away = sub(pos, self.start)
        distance = length(away)
        if not self.transition_away:
            self.transition_away = distance > LEAVE_PIXELS * px
            return
        if not self.transition_armed:
            self.transition_armed = distance < HOTSPOT_PIXELS * px
            return
        if distance <= LEAVE_PIXELS * px:
            return
        self.transition_armed = False
        if self.segment == LINE:
            self._switch_to_arc(geom.arc_transition_for(self.dir_vec, away))
        else:
            self._switch_to_line()

    def _switch_to_arc(self, transition):
        self.segment, self.transition, self.snap45 = ARC, transition, False

    def _switch_to_line(self):
        g = self.snapper.geometry(self.previous_curve)
        self.segment = LINE
        # SolidWorks: after the transition arc the line tool draws free lines again (FreeCAD's polyline
        # held the next line to the arc's tangent, so a level line after an arc came out slanted and
        # Tangent); leaving along the tangent still gets Tangent from the inference (fix160)
        self.transition = FREE
        self.free_after_arc = isinstance(g, Part.ArcOfCircle)
        self.snap45 = False

    # --- keys ----------------------------------------------------------------------------------
    def numeric_input_wanted(self):
        """SolidWorks' "Enable on-screen numeric input on entity creation" (package 22): off in
        stock FreeCAD, FreeWorks turns it on."""
        return self.state == self.SECOND and self.segment == LINE and self.numeric is None \
            and param_bool(GENERAL_GROUP, "OnScreenNumericInput", False)

    @staticmethod
    def _typed_character(key):
        if QtCore.Qt.Key_0 <= key <= QtCore.Qt.Key_9:
            return chr(ord("0") + key - QtCore.Qt.Key_0)
        if key in (QtCore.Qt.Key_Period, QtCore.Qt.Key_Comma):
            return "."
        return None

    def claims_key(self, key):
        if self.numeric_input_wanted() and self._typed_character(key) is not None:
            return True  # FreeCAD's view shortcuts on the digits wait
        return super().claims_key(key)

    def on_key(self, key):
        typed = self._typed_character(key)
        if typed is not None and self.numeric_input_wanted():
            self._open_numeric_input(typed)
            return True
        if self.state != self.SECOND or self.previous_curve == -1:
            return False
        if key == QtCore.Qt.Key_A:
            if self.segment == LINE:
                self._switch_to_arc(TANGENT)
            else:
                self._switch_to_line()
            self._move()
            return True
        if key == QtCore.Qt.Key_M:
            self._cycle_mode()
            self._move()
            return True
        return False

    def _cycle_mode(self):
        """FreeCAD's M key: line free/tangent, line perpendicular, line tangent/free, arc tangent,
        arc perpendicular left, arc perpendicular right."""
        self.snap45 = False
        self.free_after_arc = False     # a mode picked with M stays
        is_arc = isinstance(self.snapper.geometry(self.previous_curve), Part.ArcOfCircle)
        if self.segment == LINE:
            if self.transition == FREE:
                if is_arc:
                    self.segment, self.transition = ARC, TANGENT
                else:
                    self.transition = PERP_L
            elif self.transition == PERP_L:
                self.transition = FREE if is_arc else TANGENT
            elif self.transition == TANGENT:
                if is_arc:
                    self.transition = PERP_L
                else:
                    self.segment, self.transition = ARC, TANGENT
            else:
                self.transition = FREE
        else:
            if self.transition == TANGENT:
                self.transition = PERP_L
            elif self.transition == PERP_L:
                self.transition = PERP_R
            else:
                self.segment = LINE
                self.transition = TANGENT if is_arc else FREE

    # --- clicks --------------------------------------------------------------------------------
    def starts_click_drag(self):
        return self.state == self.FIRST

    def after_click_drag(self):
        # SolidWorks draws one line per press, drag and release: the chain ends there
        if self.state != self.SECOND or self.sketch.GeometryCount - 1 < self.first_curve:
            return
        self._end_chain()

    def on_double_click(self):
        # SolidWorks: a double-click ends the chain at the point just placed; the tool stays
        if self.state == self.SECOND and not self.first_segment:
            self._end_chain()
            return True
        return False

    def _end_chain(self):
        self.preview([])
        self.readout(None, "")
        if continuous_mode():
            self.reset()
        else:
            self.end()

    def cancel_current(self):
        # right click: FreeCAD's polyline keeps the tool in continuous mode and drops the chain
        if self.first_segment or not continuous_mode():
            self.end()
        else:
            self.reset()

    def on_click(self, d):
        if self.state == self.FIRST:
            self._first_click(d)
            fixed = orientation()
            if fixed is not None and infinite() and self.segment == LINE and self.transition == FREE \
                    and not self.typed_entry:
                # an infinite line held Horizontal, Vertical or at an Angle needs no second point: one
                # click puts it through the point clicked (user report 11-27, construction lines)
                dv = fixed[1]
                self.end_point = (self.start[0] + dv[0], self.start[1] + dv[1])
                self.sug2 = []
                self._place_segment(d)
            return
        pos = d.position
        if self.start is not None and length(sub(pos, self.start)) < 1e-9:
            self._end_chain()  # a second click on the same point ends the chain
            return
        self._place_segment(d)

    @staticmethod
    def _axis_pick(d):
        from . import snap
        if getattr(d, "winner", None) in (snap.AXIS, snap.AXIS_GRID):
            return d.geo
        return None

    def _first_click(self, d):
        self._first_axis = self._axis_pick(d)
        self.start = d.position
        self.virtual_sug1 = list(self.sug1)
        # a start on an end point of a line or arc: the new segment leaves it (transition data)
        for s in list(self.sug1):
            if s.type != "Coincident" or s.pos not in (I.START, I.END):
                continue
            g = self.snapper.geometry(s.geo) if s.geo >= 0 else None
            if isinstance(g, (Part.LineSegment, Part.ArcOfCircle)):
                self.previous_curve, self.previous_pos = s.geo, s.pos
                self._update_transition_data()
                if isinstance(g, Part.ArcOfCircle):
                    # SolidWorks: a line from an arc's end is free, Tangent by the inference (fix160)
                    self.transition, self.snap45, self.free_after_arc = FREE, False, True
                self.sug1.remove(s)
                break
        from .snap import all_suppressed
        # Ctrl (option): no join to an end point found by position; a Tangent Arc still needs its start end
        if self.previous_curve == -1 and not (all_suppressed() and not getattr(self, "STARTS_ON_END", False)):
            # the click took another point where a line or arc also ends (the origin wins the tie):
            # the new segment leaves that curve, as SolidWorks does (snap review 11-19, bench T8)
            hit = self._curve_end_at(self.start)
            if hit is not None:
                self.previous_curve, self.previous_pos = hit
                self._update_transition_data()
                if isinstance(self.snapper.geometry(hit[0]), Part.ArcOfCircle):
                    self.transition, self.snap45, self.free_after_arc = FREE, False, True
                self.sug1 = [s for s in self.sug1 if not (s.type == "Coincident" and s.pos != I.NONE
                             and topology.points_coincident(self.sketch, s.geo, s.pos, hit[0], hit[1]))]
        self.first_curve = self.sketch.GeometryCount
        self.first_pos = I.START
        self.transition_away = self.transition_armed = False
        self.state = self.SECOND
        self.snapper.set_reference(self.start)

    def _curve_end_at(self, point):
        """(geo, START or END) of a line or arc of the sketch that ends at point, or None."""
        if point is None:
            return None
        tol = 1e-7 * (1.0 + length(point))
        for geo, g in self.snapper.entries():
            if geo < 0 or not isinstance(g, (Part.LineSegment, Part.ArcOfCircle)):
                continue
            for pos in (I.START, I.END):
                if length(sub(I.point_of(g, pos), point)) <= tol:
                    return geo, pos
        return None

    def _end_point_of(self, d):
        """(geo, pos) when the click landed on an end point of the sketch or the origin."""
        s = next((s for s in self.sug2 if s.type == "Coincident"), None)
        if s is None:
            return None
        if s.geo == I.ROOT and s.pos == I.START:
            return (I.ROOT, I.START)
        if s.geo >= 0 and s.pos in (I.START, I.END):
            return (s.geo, s.pos)
        return None

    def _place_segment(self, d):
        if self.segment == ARC and (self.arc is None or not math.isfinite(self.arc[1]) or abs(self.arc[1]) < 1e-9):
            return
        close = False
        self.ends_chain = False
        target = None if self.typed_entry else self._end_point_of(d)
        if target is not None and self.first_pos != I.NONE:
            if topology.points_coincident(self.sketch, target[0], target[1], self.first_curve, self.first_pos):
                close = True
            elif self.segment == LINE:
                # SolidWorks: a segment ending on a point joined to the chain's first point
                # through other sketch entities closes a profile too, and the tool ends
                self.ends_chain = topology.closes_profile(self.sketch, self.first_curve, self.first_pos,
                                                          target[0], target[1])
        sk = self.sketch
        segment, transition, arc = self.segment, self.transition, self.arc
        sug1, virtual_sug1, sug2 = list(self.sug1), list(self.virtual_sug1), list(self.sug2)
        typed_length = self.typed_length
        if typed_length <= 0 and segment == LINE and transition == FREE and not self.typed_entry \
                and orientation() is not None and fixed_length() > 0:
            typed_length = fixed_length()          # the page's Length: kept as a dimension too
        adds_dimension = param_bool(GENERAL_GROUP, "NumericInputAddsDimension", True)
        # SolidWorks' Options > Sketch "Create dimension only when value is entered" off: with
        # on-screen numeric input on, every line drawn gets its dimension, typed or clicked
        dimension_clicked = (segment == LINE and adds_dimension and typed_length <= 0
                             and param_bool(GENERAL_GROUP, "OnScreenNumericInput", False)
                             and not param_bool(GENERAL_GROUP, "DimensionOnlyWhenEntered", True))
        reversed_arc = segment == ARC and arc[2] > arc[3]
        fixed = orientation() if segment == LINE and transition == FREE and not self.typed_entry else None
        endless = segment == LINE and infinite()
        end_axis = self._axis_pick(d) if self._first_axis is not None else None
        decision = d

        def body():
            from .toolbase import automatic_relations
            if endless:
                a = App.Vector(self.start[0], self.start[1], 0)
                b = App.Vector(self.end_point[0], self.end_point[1], 0)
                d = b - a
                if d.Length < 1e-9:
                    return None, I.END
                d.normalize()
                from .. import geomkeep
                if fixed is not None:
                    # The one-click tool supplies a synthetic second point
                    # to indicate direction. Keep the real click centered.
                    segment_geo = Part.LineSegment(a - d * INFINITE_REACH, a + d * INFINITE_REACH)
                else:
                    segment_geo = Part.LineSegment(a - d * INFINITE_REACH, b + d * INFINITE_REACH)
                geo = self.add_geometry(geomkeep.mark_infinite(segment_geo))
                if fixed is not None and fixed[0] in ("Horizontal", "Vertical"):
                    sk.addConstraint(Sketcher.Constraint(fixed[0], geo))
                elif fixed is not None and fixed[0] == "Angle":
                    sk.addConstraint([Sketcher.Constraint("Angle", geo, math.atan2(d.y, d.x))])
                else:
                    # the Horizontal / Vertical the pointer showed, as for a line with ends
                    self.add_relations([s for s in sug1 + sug2 if s.type in ("Horizontal", "Vertical")][:1],
                                       geo, I.END)
                # the clicked points lie on it (SolidWorks' infinite line has no end points)
                for sug in ((sug1 if sug1 else virtual_sug1) + sug2 if automatic_relations() else ()):
                    if sug.type == "Coincident" and sug.geo is not None and sug.pos in (I.START, I.END, I.MID):
                        try:
                            sk.addConstraint(Sketcher.Constraint("PointOnObject", sug.geo, sug.pos, geo))
                        except Exception as _fw_err:
                            _fw_log("fwsketch/line.py:504", _fw_err)
                return geo, I.END        # transaction() recomputes (solves) the sketch
            if segment == LINE:
                start, end = self.start, self.end_point
                if fixed is not None:
                    sug1[:] = [s for s in sug1 if s.type not in ("Horizontal", "Vertical")]
                start, end, _own = R.line_relations(sk, self.snapper.geometry, sug1 or virtual_sug1, sug2, start, end,
                                                    virtual_start=not sug1, may_move=typed_length <= 0 and fixed is None
                                                    and automatic_relations())
                geo = self.add_geometry(Part.LineSegment(App.Vector(start[0], start[1], 0), App.Vector(end[0], end[1], 0)))
            else:
                center, radius, a0, a1, arc_angle = arc
                circle = Part.Circle(App.Vector(center[0], center[1], 0), App.Vector(0, 0, 1), abs(radius))
                geo = self.add_geometry(Part.ArcOfCircle(circle, min(a0, a1), max(a0, a1)))
            start_pos = I.END if reversed_arc else I.START
            end_pos = I.START if reversed_arc else I.END
            if segment == LINE and typed_length > 0 and adds_dimension:
                # the typed length stays as the segment's dimension (SolidWorks; package 27 option)
                sk.addConstraint([Sketcher.Constraint("Distance", geo, typed_length)])
            # Automatic Relations off: no join to an entity that was there before the chain (the
            # chain's own segments still join, as in SolidWorks)
            outside = 0 <= self.previous_curve < self.first_curve
            if self.previous_pos != I.NONE and not (outside and not automatic_relations()):
                kind = "Coincident"
                if not self.suppress_transition and self.previous_curve != -1:
                    if transition == TANGENT:
                        kind = "Tangent"
                        if getattr(self, "STARTS_ON_END", False) and _tangent_arc_free():
                            # SW GUI read G10b: Ctrl at the Tangent Arc's end click leaves out its
                            # Tangent (an automatic relation in SolidWorks); the arc still starts there
                            kind = "Coincident"
                    elif transition in (PERP_L, PERP_R):
                        kind = "Perpendicular"
                # added as lists: a single add solves and redraws the whole sketch by itself; the
                # sketch is solved once by add_relations or transaction() (review 1119 perf3)
                sk.addConstraint([Sketcher.Constraint(kind, self.previous_curve, self.previous_pos, geo, start_pos)])
                if kind == "Tangent" and segment == LINE and automatic_relations():
                    _level_too(sk, geo)
                if kind == "Coincident" and segment == LINE and automatic_relations():
                    _through_center(sk, self.snapper.geometry(self.previous_curve), self.previous_curve, geo)
                if segment == ARC and self.snap45 and not close:
                    degrees = abs(round(arc[4] / (math.pi / 4)) * 45)
                    sk.addConstraint([Sketcher.Constraint("Angle", geo, math.radians(degrees))])
                if close:
                    sk.addConstraint([Sketcher.Constraint("Coincident", geo, end_pos, self.first_curve, self.first_pos)])
            if segment == LINE and fixed is not None:
                name, dv, angle = fixed
                if name in ("Horizontal", "Vertical"):
                    sk.addConstraint([Sketcher.Constraint(name, geo)])
                else:
                    seg = sk.Geometry[geo]
                    dd = seg.EndPoint - seg.StartPoint
                    want = angle + (math.pi if math.cos(math.atan2(dd.y, dd.x) - angle) < 0 else 0.0)
                    sk.addConstraint([Sketcher.Constraint("Angle", geo, want)])
            if close:
                self.add_relations([s for s in sug2 if s.type != "Coincident"], geo, end_pos)
            else:
                if sug1:
                    self.add_relations(sug1, geo, start_pos)     # a clockwise arc starts at its END
                # Two free clicks snapped to the same axis hold the origin
                # on the line extension. Neither endpoint is fixed. Batch
                # with the direction so the usual solver checks apply once.
                if (self._first_axis is not None and self.first_segment and segment == LINE
                        and self.previous_pos == I.NONE and not sug1 and not virtual_sug1
                        and not self.typed_entry and fixed is None and transition == FREE
                        and end_axis == self._first_axis and len(sug2) == 1
                        and sug2[0].geo == I.GEO_UNDEF
                        and sug2[0].type == ("Horizontal" if self._first_axis == I.H_AXIS else "Vertical")
                        and automatic_relations()):
                    R.add_without_redundancy(sk, [R.Pending(sug2[0].type, geo),
                                                  R.Pending("PointOnObject", I.ROOT, I.START, geo)])
                else:
                    added = self.add_relations(sug2, geo, end_pos)
                    if (added == 0 and len(sug2) == 1 and sug2[0].type == "Tangent"
                            and segment == LINE and transition == FREE and fixed is None and not self.typed_entry
                            and decision.winner == _S.ARC_TANGENT and automatic_relations()):
                        self._retain_quadrant_direction(decision, geo, sug2[0].geo)
            if dimension_clicked:
                seg = sk.Geometry[geo]
                k = sk.ConstraintCount
                before = set(holdstill._spare(sk))
                sk.addConstraint([Sketcher.Constraint("Distance", geo, (seg.EndPoint - seg.StartPoint).Length)])
                sk.solve()
                if set(holdstill._spare(sk)) - before:
                    sk.delConstraint(k)      # it would over-define the sketch: left out
            # no sk.solve() here: transaction() recomputes the sketch right after, which solves it
            # (a solve here solved a 2000-entity sketch twice per click, fix152)
            return geo, end_pos

        geo, end_pos = self.transaction("Add arc to sketch polyline" if segment == ARC else "Add line to sketch polyline",
                                        body)
        if endless:
            # one infinite line per two clicks: the next click starts a new one
            self.first_segment = True
            self.sug1, self.sug2, self.virtual_sug1 = [], [], []
            self._end_chain()
            return
        self.first_segment = False
        if close:
            self.first_segment = True
            self.preview([])
            self.readout(None, "")
            if close_keeps_tool():
                self.reset()  # option: the chain ends, the Line tool stays for the next profile
            else:
                self.end()  # SolidWorks: a closed profile ends the Line tool
            return
        self.sug1 = []
        self.virtual_sug1 = list(sug2)
        self.sug2 = []
        self.previous_curve, self.previous_pos = geo, end_pos
        self._update_transition_data()
        self.transition_away = self.transition_armed = False
        # SolidWorks: the line after a transition arc is free; Tangent comes from the inference
        # when it leaves along the arc's tangent (fix160)
        self.transition = FREE
        self.free_after_arc = segment == ARC
        self.segment = LINE
        self.snap45 = False
        self.end_point = self.start
        self.snapper.set_reference(self.start)
        if self.ends_chain:
            self.ends_chain = False
            self.preview([])
            self.readout(None, "")
            if close_keeps_tool():
                self.reset()
            else:
                self.end()

    def _retain_quadrant_direction(self, d, geo, circle):
        # At a constrained quadrant the axis is equivalent to tangency, even if the solver drops whole-curve Tangent.
        sk = self.sketch
        if (circle < 0 or circle != d.geo or _S.inference_suppressed()
                or R._problem(sk) or getattr(sk, "MalformedConstraints", ())):
            return
        geometry = sk.Geometry
        if not (circle < len(geometry) and isinstance(geometry[circle], Part.Circle)
                and 0 <= geo < len(geometry) and isinstance(geometry[geo], Part.LineSegment)):
            return
        line = geometry[geo]
        a, b, c = line.StartPoint, line.EndPoint, geometry[circle].Center
        eps = 1e-7
        if abs(a.x - c.x) < eps and abs(b.y - a.y) < eps and abs(b.x - a.x) > eps:
            radial, direction = "Vertical", "Horizontal"
        elif abs(a.y - c.y) < eps and abs(b.x - a.x) < eps and abs(b.y - a.y) > eps:
            radial, direction = "Horizontal", "Vertical"
        else:
            return
        if self.first_segment:
            prev, pos = geo, I.START
        else:
            prev, pos = self.previous_curve, self.previous_pos
            if prev < 0 or pos not in (I.START, I.END):
                return
        required = {("PointOnObject", prev, pos, circle, I.NONE),
                    (radial, prev, pos, circle, I.MID)}
        if not self.first_segment:
            required.add(("Coincident", prev, pos, geo, I.START))
        for constraint in sk.Constraints:
            if constraint.Type in ("PointOnObject", radial, "Coincident") and constraint.IsActive and constraint.Driving:
                required.discard((constraint.Type, constraint.First, constraint.FirstPos,
                                  constraint.Second, constraint.SecondPos))
        if not required:
            self.add_relations([R.Suggestion(direction)], geo, I.END)

    def _update_transition_data(self):
        """dir_vec and start from the end (previous_pos) of previous_curve, after the solver."""
        g = self.snapper.geometry(self.previous_curve)
        if isinstance(g, Part.LineSegment):
            a, b = (g.StartPoint.x, g.StartPoint.y), (g.EndPoint.x, g.EndPoint.y)
            d = sub(b, a)
            if self.previous_pos == I.START:
                d = (-d[0], -d[1])
                self.start = a
            else:
                self.start = b
        elif isinstance(g, Part.ArcOfCircle):
            s, e = I.arc_ends_ccw(g)
            c = (g.Center.x, g.Center.y)
            if self.previous_pos == I.START:
                self.start = s
                r = sub(s, c)
                d = (r[1], -r[0])     # (0, 0, -1) x r
            else:
                self.start = e
                r = sub(e, c)
                d = (-r[1], r[0])     # (0, 0, 1) x r
        else:
            return
        n = length(d)
        self.dir_vec = (d[0] / n, d[1] / n) if n > 0 else (1.0, 0.0)


    # --- SolidWorks' right-click menu in the Line tool (package 23) -------------------------
    def _right_click(self):
        if not param_bool(GENERAL_GROUP, "LineContextMenu", False):
            super()._right_click()  # ends the chain, or the tool
            return
        from PySide import QtGui, QtWidgets
        import FreeCADGui as Gui
        if self.menu is not None:
            try:
                self.menu.close()
            except RuntimeError as _fw_err:
                _fw_log("fwsketch/line.py:639", _fw_err)
        self._close_numeric_input()
        menu = QtWidgets.QMenu(Gui.getMainWindow())
        menu.setObjectName("SketcherLineContextMenu")
        menu.setAttribute(QtCore.Qt.WA_DeleteOnClose)
        select = menu.addAction("Select")
        select.setObjectName("Select")
        select.triggered.connect(self.end)
        end_chain = menu.addAction("End Chain (double-click)")
        end_chain.setObjectName("EndChain")
        end_chain.setEnabled(not self.first_segment)
        end_chain.triggered.connect(self._end_chain)
        can_toggle = self.state == self.SECOND and self.previous_curve != -1
        arc = menu.addAction("Switch to Line\tA" if self.segment == ARC else "Switch to Arc\tA")
        arc.setObjectName("SwitchArc")
        arc.setEnabled(can_toggle)
        arc.triggered.connect(lambda: self.on_key(QtCore.Qt.Key_A))
        self.menu = menu
        menu.popup(QtGui.QCursor.pos())

    # --- on-screen numeric input (packages 22, 27) ------------------------------------------
    def _open_numeric_input(self, first):
        _LengthBox.open_for(self, first, self._accept_typed_length)

    def _close_numeric_input(self):
        box, self.numeric = getattr(self, "numeric", None), None
        if box is not None:
            try:
                box.hide()
                box.deleteLater()
            except RuntimeError as _fw_err:
                _fw_log("fwsketch/line.py:678", _fw_err)
        try:
            self.quarter.setFocus()
        except RuntimeError as _fw_err:
            _fw_log("fwsketch/line.py:682", _fw_err)

    def pending_length_target(self):
        if self.segment != LINE:
            return None
        return self._chain_token, self.start, self.previous_curve, self.sketch.GeometryCount

    def pending_length_direction(self):
        return sub(self.end_point, self.start) if self.end_point is not None else (0.0, 0.0)

    def _accept_typed_length(self, value):
        from ..paramedit import document_ready
        from . import toolbase
        if (toolbase.active() is not self or not document_ready(self.sketch)
                or self.state != self.SECOND or self.segment != LINE or not value > 0 or self.start is None):
            self._close_numeric_input()
            return
        d = self.pending_length_direction()
        if length(d) < 1e-9:
            # Enter immediately after the start point has no direction yet.
            # Keep the value while the pointer moves, then accept Enter again.
            if self.numeric is not None:
                toolbase._retry_input(self.numeric.edit, "Point along the line, then press Enter.")
            return
        self._close_numeric_input()
        end = add(self.start, mul(unit(d), value))
        # the segment's own relations (Horizontal, Vertical) still apply; nothing under the
        # pointer is joined to the typed end, and a typed segment never closes the chain
        self.typed_entry = True
        self.end_point = end
        self.sug2 = [s for s in self.sug2 if s.type in ("Horizontal", "Vertical") and s.geo == I.GEO_UNDEF
                     and s.pos == I.NONE]
        self.typed_length = value
        try:
            self._place_segment(self.decision)
        finally:
            self.typed_length = 0.0
            self.typed_entry = False
        self._move()


class _LengthBox(QtCore.QObject):
    """The small box the typed length goes into; Enter accepts, Esc closes only the box."""
    accepted = QtCore.Signal(float)
    cancelled = QtCore.Signal()

    @classmethod
    def open_for(cls, tool, first, accept):
        from PySide import QtGui
        box = cls(tool.viewport, first)
        tool._bind_numeric(box, accept)
        pos = tool.viewport.mapFromGlobal(QtGui.QCursor.pos())
        box.move(pos.x() + 18, pos.y() + 18)
        box.show()
        box.setFocus()

    def __init__(self, parent, first):
        from PySide import QtWidgets
        super().__init__(parent)
        self.edit = QtWidgets.QLineEdit(parent)
        self.edit.setObjectName("FreeWorksLengthBox")
        self.edit.setFixedWidth(90)
        self.edit.setText(first)
        self.edit.installEventFilter(self)
        self.edit.returnPressed.connect(self._accept)

    def eventFilter(self, obj, event):
        if not isinstance(event, QtCore.QEvent):
            return False     # PySide on Windows can hand a filter a stale wrapper (a QWidgetItem) instead
        if event.type() == QtCore.QEvent.KeyPress and event.key() == QtCore.Qt.Key_Escape:
            self.cancelled.emit()
            return True
        return False

    def _accept(self):
        from .toolbase import _input_value
        value = _input_value(self.edit)
        if value is None:
            return
        self.accepted.emit(value)

    def move(self, x, y):
        self.edit.move(x, y)

    def show(self):
        self.edit.show()

    def hide(self):
        self.edit.hide()

    def close(self):
        self.hide()
        self.deleteLater()

    def setFocus(self):
        self.edit.setFocus()
        self.edit.end(False)

    def deleteLater(self):
        self.edit.deleteLater()
        super().deleteLater()


class MidpointLineTool(SketchTool):
    """SolidWorks' Midpoint Line (package 25): the first click is the middle, the second one
    end; the other end mirrors it. A first click on a point gives a Symmetric (Midpoint) about
    it; on a curve or in free space the middle stays free."""

    def __init__(self, gdoc, sketch, construction=False):
        super().__init__(gdoc, sketch, construction)
        self.reset()

    def icon_name(self):
        return "Sketcher_Pointer_Create_Line"

    def title(self):
        return "Midpoint Line"

    def reset(self):
        super().reset()
        self.mid = None
        self.ends = None
        self._chain_token = object()
        self.sug1, self.sug2 = [], []

    def pending_length_target(self):
        return self._chain_token, self.mid, self.sketch.GeometryCount

    def pending_length_direction(self):
        return sub(self.ends[1], self.mid) if self.ends is not None else (0.0, 0.0)

    def _accept_typed_length(self, value):
        from ..paramedit import document_ready
        from . import toolbase
        if (toolbase.active() is not self or not document_ready(self.sketch)
                or self.state != self.SECOND or not value > 0 or infinite() or orientation() is not None):
            if getattr(self, "numeric", None) is not None:
                self._close_values_box(focus=False)
            return
        if length(self.pending_length_direction()) < 1e-9:
            if getattr(self, "numeric", None) is not None:
                toolbase._retry_input(self.numeric.edit, "Point along the line, then press Enter.")
            return
        if getattr(self, "numeric", None) is not None:
            self._close_values_box()
        self._place_midpoint(self.ends[1], value)

    def numeric_input_wanted(self):
        return (self.state == self.SECOND and getattr(self, "numeric", None) is None
                and param_bool(GENERAL_GROUP, "OnScreenNumericInput", False)
                and orientation() is None and not infinite())

    def claims_key(self, key):
        if LineTool._typed_character(key) is not None and self.numeric_input_wanted():
            return True
        return super().claims_key(key)

    def on_key(self, key):
        first = LineTool._typed_character(key)
        if first is None or not self.numeric_input_wanted():
            return False
        _LengthBox.open_for(self, first, self._accept_typed_length)
        return True

    def _span(self, pos, fixed, size, endless):
        # Parameters measures the whole line. The pointer chooses its side
        # and each arm extends half the specified distance from the center.
        half = sub(pos, self.mid)
        if fixed is not None:
            x, y = fixed[1]
            projection = x * half[0] + y * half[1]
            if size > 0:
                projection = .5 * size if projection >= 0 else -.5 * size
            half = mul(fixed[1], projection)
        elif size > 0 and length(half) > 0:
            half = mul(unit(half), .5 * size)
        if endless and length(half) > 1e-9:
            half = add(half, mul(unit(half), INFINITE_REACH))
        return sub(self.mid, half), add(self.mid, half)

    def on_move(self, p, px):
        self.preview_alignments = ()
        if self.state == self.FIRST:
            self.snapper.set_reference(None)
            d = self.snap(p, px)
            self.preview([])
            self.readout(d.position, "")
            self.sug1 = self.seek(d.position, (0.0, 0.0))
            return self.sug1
        self.snapper.set_reference(self.mid)
        d = self.snap(p, px)
        fixed, endless = orientation(), infinite()
        size = fixed_length() if fixed is not None and not endless else 0.0
        start, end = self.ends = self._span(d.position, fixed, size, endless)
        self.preview([[start, end]], points=[self.mid])
        self.readout(end, "(%s)" % fmt_length(length(sub(end, start))))
        self.sug2 = []
        if length(sub(d.position, end)) < 1e-7:
            self.sug2 = self.seek(end, (0., 0.) if fixed else sub(end, start))
        return self.sug2

    def on_click(self, d):
        if self.state == self.FIRST:
            self.mid = d.position
            self.state = self.SECOND
            self.snapper.set_reference(self.mid)
            return
        if self.ends is not None:
            self._place_midpoint(d.position)

    @staticmethod
    def _middle_tangent(sug1, sug2):
        """The circle or arc the line's middle is on and the line runs along the tangent of: taken out of sug2,
        because line and curve as wholes, with the middle on the curve as well, say the same thing twice."""
        for s in sug2:
            if s.type == "Tangent" and s.pos == I.NONE and s.geo >= 0 and any(
                    h.geo == s.geo and (h.type == "PointOnObject" or h.type == "Coincident" and h.pos in (I.START, I.END))
                    for h in sug1):
                sug2.remove(s)
                return s.geo
        return I.GEO_UNDEF

    def _place_midpoint(self, pos, typed_length=0.0):
        fixed, endless = orientation(), infinite()
        size = fixed_length() if fixed is not None and not endless else typed_length
        start, end = self._span(pos, fixed, size, endless)
        if length(sub(end, start)) < 1e-9:
            return
        sug1, sug2 = list(self.sug1), list(self.sug2)
        if typed_length > 0 or endless or length(sub(end, self.ends[1])) > 1e-7:
            # The old pointer contact is not at the resized endpoint.
            sug2 = [s for s in sug2 if not fixed and s.type in ("Horizontal", "Vertical")
                    and s.geo == I.GEO_UNDEF and s.pos == I.NONE]
        sk = self.sketch

        def body():
            segment = Part.LineSegment(App.Vector(start[0], start[1], 0), App.Vector(end[0], end[1], 0))
            if endless:
                from .. import geomkeep
                geomkeep.mark_infinite(segment)
            geo = self.add_geometry(segment)
            if fixed is not None:
                if fixed[0] == "Angle":
                    angle = math.atan2(end[1]-start[1], end[0]-start[0])
                    sk.addConstraint([Sketcher.Constraint("Angle", geo, angle)])
                else:
                    sk.addConstraint([Sketcher.Constraint(fixed[0], geo)])
            if size > 0 and param_bool(GENERAL_GROUP, "NumericInputAddsDimension", True):
                sk.addConstraint([Sketcher.Constraint("Distance", geo, size)])
            # the middle is not the line's start: what it snapped to goes to a helper point below, not to the line
            tangent = self._middle_tangent(sug1, sug2)
            R.line_relations(sk, self.snapper.geometry, [], sug2, self.mid, end, may_move=False, quiet=True)
            R.remove_redundant_hv(sk, sug1, sug2, self.snapper.geometry, self.mid, end)
            from .toolbase import automatic_relations
            held, via = False, None         # via: the point that holds the line's middle
            mids = R.resolve_model(self.snapper, sug1) if automatic_relations() else []
            for s in mids:
                if s.type == "Coincident" and s.pos != I.NONE:
                    sk.addConstraint(Sketcher.Constraint("Symmetric", geo, I.START, geo, I.END, s.geo, s.pos))
                    held, via = True, (s.geo, s.pos)
                    break
            if not held and mids:
                # the middle on a curve, a line's midpoint or a quadrant: SolidWorks relates the
                # line's midpoint there; FreeCAD has no such point, so a hidden helper point holds it
                from . import helpers
                h = helpers.lock_line_middle(sk, geo, self.mid, mids, lambda sugs, h: self.add_relations(sugs, h, I.MID))
                via = (h, I.MID) if h is not None else None
            if tangent != I.GEO_UNDEF and via is not None and automatic_relations():
                R.add_without_redundancy(sk, [R.Pending("Tangent", geo, I.NONE, tangent, I.NONE, *via)])
            self.add_relations(sug2, geo, I.END)
            # solved by transaction() right after (review 1119 perf3: one solve a tool action)
            return geo

        self.transaction("Add sketch midpoint line", body)
        self.finish_or_continue()


CLOSE_KEEPS_OPTION = "FwLineCloseKeepsTool"


def close_keeps_tool():
    """Option (off by default): closing a profile ends only the chain; the Line tool stays active
    for the next profile, as in SolidWorks. Off: a closed profile ends the Line tool (as before)."""
    return param_bool(GENERAL_GROUP, CLOSE_KEEPS_OPTION, False)


def _through_center(sk, prev, prev_geo, geo):
    """SolidWorks (sw-snap-01 s05, option FwNormalLineThroughCenter, off by default): a line that
    leaves an arc's end along the arc's radius gets the arc's centre On the line."""
    from .snap import normal_line_through_center, all_suppressed
    if not isinstance(prev, Part.ArcOfCircle) or not normal_line_through_center() or all_suppressed():
        return
    seg = sk.Geometry[geo]
    d = seg.EndPoint - seg.StartPoint
    radial = seg.StartPoint - prev.Center
    if d.Length < 1e-9 or radial.Length < 1e-9:
        return
    sin_off = abs(d.x * radial.y - d.y * radial.x) / (d.Length * radial.Length)
    if sin_off > 1e-6:
        # (the pointer's radial snap puts the end exactly there. An end that took another snap a fraction of a degree
        # beside it stays there: the relation turned the line, or moved the arc)
        return
    sk.addConstraint([Sketcher.Constraint("PointOnObject", prev_geo, I.MID, geo)])


_POINT_WINNERS = ("SketchPoint", "Midpoint", "Quadrant", "Intersection")   # snap.SKETCH_POINT ... (a point under the pointer)


def S_shift_held():
    from . import snap
    return snap.shift_held()


def start_line(construction=False):
    gdoc, sketch = edited_sketch()
    from .toolbase import active, _redraw_tool_buttons
    command = "FreeWorks_Centerline" if construction else "FreeWorks_Line"
    t = active()
    if type(t) is LineTool and t.state == t.SECOND and t.sketch is sketch:
        # SolidWorks: Line or Centerline picked (right-click or toolbar) in the middle of a chain keeps
        # the chain going from its last point; only For construction changes (sketch RMB hand check 11-12)
        t.construction = construction
        # Reusing the same tool skips begin() and the command wrapper's
        # new-instance assignment. Toggle the command just chosen next time.
        t._fw_command = command
        _tick_construction_box(construction)
        _redraw_tool_buttons()
        return t
    tool = LineTool(gdoc, sketch, construction)
    # Both variants intentionally use "Line" for hints and status text.
    tool._fw_command = command
    tool.begin()
    return tool


def _tick_construction_box(on):
    try:
        from PySide import QtWidgets
        import FreeCADGui as Gui
        mw = Gui.getMainWindow()
        for box in mw.findChildren(QtWidgets.QCheckBox):
            if box.objectName() in ("SWLineForConstruction", "SWCenterlineForConstruction") and box.isChecked() != bool(on):
                was = box.blockSignals(True)
                box.setChecked(bool(on))
                box.blockSignals(was)
    except Exception as _fw_err:
        _fw_log("fwsketch/line.py:857", _fw_err)


def start_centerline():
    """SolidWorks' Centerline: the Line tool with For construction on."""
    return start_line(construction=True)


def start_midpoint_line():
    gdoc, sketch = edited_sketch()
    tool = MidpointLineTool(gdoc, sketch)
    tool.begin()
    return tool


def _tangent_arc_free():
    """Snap/FwTangentArcAutomatic (on by default, Options > Relations/Snaps) and Ctrl held (with
    "Ctrl leaves out relations in every tool"): the Tangent Arc adds no Tangent at its start."""
    try:
        from .snap import all_suppressed, _snap_option
        return _snap_option("FwTangentArcAutomatic") and all_suppressed()
    except Exception:
        return False
