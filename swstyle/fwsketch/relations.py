# SPDX-License-Identifier: LGPL-2.1-or-later
"""Automatic relations for a FreeWorks tool: what the snap decided becomes the sketch relations
of the new element, with the over-defining ones left out. Port of the FreeWorks
DrawSketchHandler auto-constraint code (appendSnapAutoConstraints, seekAlignmentAutoConstraint,
removeRedundantHorizontalVertical, generateOneAutoConstraintFromSuggestion,
removeRedundantAutoConstraints) to the stock sketch Python API.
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
import Part
import Sketcher

from . import inference as I
from . import guides as G
from . import snap as S

VERTEX, VERTEX_NO_TANGENCY, CURVE = "vertex", "vertex_no_tangency", "curve"
START_OR_END = (I.START, I.END)

# SolidWorks names where they differ from FreeCAD's
_NAMES = {"Symmetric": "Midpoint", "MidpointOf": "Midpoint", "PointOnObject": "On edge"}


class Suggestion:
    __slots__ = ("type", "geo", "pos", "ellipse_tangent_jump", "middle", "at_start")

    def __init__(self, type, geo=I.GEO_UNDEF, pos=I.NONE, *, ellipse_tangent_jump=False, middle=False):
        self.type, self.geo, self.pos = type, geo, pos
        self.ellipse_tangent_jump = ellipse_tangent_jump
        self.at_start = False       # Tangent of a line at its start, which another relation holds on the curve
        self.middle = middle        # On edge at an arc's middle: it becomes Midpoint (helpers.py), so that symbol shows

    def __repr__(self):
        return "Suggestion(%s, %s, %s)" % (self.type, self.geo, self.pos)

    def key(self):
        return (self.type, self.geo, self.pos)


GENERAL_GROUP = "User parameter:BaseApp/Preferences/Mod/Sketcher/General"
NO_CURVE_PERP_OPTION = "FwNoCurvePerpendicular"


def no_curve_perpendicular():
    """SolidWorks' Perpendicular holds two lines only (its relation table), so
    a line square to a circle or arc gets no Perpendicular: ending on the curve on its radius it is On edge
    only, leaving a point of the curve along its radius the curve's centre goes On the line (as SolidWorks
    keeps a line leaving an arc's end along its radius, sw-snap-01 s05; G13: no Perpendicular)."""
    try:
        import FreeCAD as App
        return App.ParamGet(GENERAL_GROUP).GetBool(NO_CURVE_PERP_OPTION, False)
    except Exception:
        return False
_box_pending = [False]


def _quadrant_at(snapper, geos, position, tol=1e-6):
    """(geo, centre) when position is a quadrant of one of geos' circles or arcs, else None."""
    for geo in geos:
        g = snapper.geometry(geo)
        if not isinstance(g, (Part.Circle, Part.ArcOfCircle)):
            continue
        c = I.point_of(g, I.MID)
        dx, dy = position[0] - c[0], position[1] - c[1]
        r = g.Radius
        if (abs(dx) < tol and abs(abs(dy) - r) < tol) or (abs(dy) < tol and abs(abs(dx) - r) < tol):
            return geo, c
    return None


def ask_about_skipped():
    """SolidWorks (study 12, package 37): one box per operation, "The automatic relations
    inferred by this operation would over define the sketch. They will not be added.", with a
    Don't show again box (Mod/Sketcher/General WarnAutoRelationsOverDefine). Not modal: the
    tool keeps running underneath."""
    if not App.GuiUp:
        return
    try:
        if not App.ParamGet(GENERAL_GROUP).GetBool("WarnAutoRelationsOverDefine", True):
            return
    except Exception:
        return
    if _box_pending[0]:
        return
    _box_pending[0] = True
    from PySide import QtCore, QtWidgets
    import FreeCADGui as Gui

    def show():
        _box_pending[0] = False
        main = Gui.getMainWindow()
        if main is None or main.findChild(QtWidgets.QMessageBox, "AutoRelationsOverDefine") is not None:
            return
        box = QtWidgets.QMessageBox(QtWidgets.QMessageBox.Warning, "Automatic Relations",
                                    "The automatic relations inferred by this operation would over define "
                                    "the sketch. They will not be added.", QtWidgets.QMessageBox.Ok, main)
        box.setObjectName("AutoRelationsOverDefine")
        check = QtWidgets.QCheckBox("Don't show again")
        box.setCheckBox(check)
        box.setAttribute(QtCore.Qt.WA_DeleteOnClose)
        box.setWindowModality(QtCore.Qt.NonModal)
        box.setAttribute(QtCore.Qt.WA_ShowWithoutActivating)  # the pointer and keys stay with the sketch

        def finished(_result):
            if check.isChecked():
                App.ParamGet(GENERAL_GROUP).SetBool("WarnAutoRelationsOverDefine", False)
        box.finished.connect(finished)
        box.show()

    QtCore.QTimer.singleShot(0, show)


ASK = [ask_about_skipped]  # replaced by the unit tests


def note_skipped(type, ask=False):
    """The 5 s status-bar note of patch 05; with ask, package 37's box as well (a relation that
    clashes, not a mere repeat)."""
    if ask:
        ASK[0]()
    if not App.GuiUp:
        return
    try:
        import FreeCADGui as Gui
        Gui.getMainWindow().showMessage("Automatic %s relation left out: it would over-define the sketch"
                                        % _NAMES.get(type, type), 5000)
    except Exception as _fw_err:
        _fw_log("fwsketch/relations.py:127", _fw_err)


def _add_tangent(snapper, out, geo, direction):
    g = snapper.geometry(geo)
    if g is None:
        return
    if type(g) is Part.LineSegment:
        ld = (g.EndPoint.x - g.StartPoint.x, g.EndPoint.y - g.StartPoint.y)
        n1, n2 = G.length(direction), G.length(ld)
        if n1 < 1e-8 or n2 < 1e-8 or abs(G.dot(direction, ld)) / (n1 * n2) > 0.995:
            return
    out.append(Suggestion("Tangent", geo))


TOUCH_SIN = 0.035   # about 2 degrees: a new circle counts as tangent where it touches within this


def _add_tangent_if_touching(snapper, out, geo, direction, position):
    """A circle rim (or a pick) snapped to a line's midpoint or a circle's quadrant: Tangent only
    when the new circle already touches that curve there, else no relation, so the circle stays
    where it was dragged on the click (snap review 11-19, T2a/T2b/T9b; coordinator: SW way).
    direction = centre of the new circle to the snapped point; zero = unknown (no Tangent)."""
    g = snapper.geometry(geo)
    n1 = G.length(direction)
    if g is None or n1 < 1e-8:
        return
    if type(g) is Part.LineSegment:
        ld = (g.EndPoint.x - g.StartPoint.x, g.EndPoint.y - g.StartPoint.y)
        n2 = G.length(ld)
        if n2 < 1e-8 or abs(G.dot(direction, ld)) / (n1 * n2) > TOUCH_SIN:
            return
    elif isinstance(g, (Part.Circle, Part.ArcOfCircle)):
        r = (position[0] - g.Center.x, position[1] - g.Center.y)
        n2 = G.length(r)
        if n2 < 1e-8 or abs(direction[0] * r[1] - direction[1] * r[0]) / (n1 * n2) > TOUCH_SIN:
            return
    else:
        return
    out.append(Suggestion("Tangent", geo))


def _line_on_axis(snapper, axis, position, skip):
    """A sketch line lying along the X (H_AXIS) or Y axis (V_AXIS) and passing through position:
    the crossing found with the axis is SolidWorks' crossing with that line (FwIntersectionOnAxisLine)."""
    k = 1 if axis == I.H_AXIS else 0
    for entry in getattr(snapper, "current_geometry", None) or ():
        geo, g = entry[0], entry[1]
        if geo in skip or I.is_axis(geo) or type(g) is not Part.LineSegment:
            continue
        a, b = g.StartPoint, g.EndPoint
        if abs(a[k]) > 1e-7 or abs(b[k]) > 1e-7:
            continue
        lo, hi = sorted((a[1 - k], b[1 - k]))
        if abs(position[k]) <= 1e-7 and lo - 1e-7 <= position[1 - k] <= hi + 1e-7:
            return geo
    return None


def _tilted(g):
    """An ellipse whose axes are not horizontal and vertical: its axis ends are not level with
    the centre, so only On Entity holds them."""
    try:
        u = g.XAxis
        return abs(u.x) > 1e-9 and abs(u.y) > 1e-9
    except Exception:
        return False


HELD_PULL_MM = 1e-3     # an end held by a point or curve that is already there gets H/V only when it is level to this
HOLDS = ("Coincident", "PointOnObject", "Symmetric", "MidpointOf")     # relations that hold an end on what is there
AXIS_RELATIONS = False   # True: an end snapped onto the hidden origin axes gets On (FreeCAD)


def from_decision(snapper, d, target, direction):
    """Suggestions for the snap decision d, or None when the decision says nothing specific
    (snapping to objects off, or a curve target on a sketch curve)."""
    vertex = target in (VERTEX, VERTEX_NO_TANGENCY)
    straight = G.length(direction) > 1e-8       # the new element is a line from the last click to this point
    out = []
    if vertex and snapper.p.alignment_adds_relation:
        for geo, pos, horizontal in d.aligned_points:
            out.append(Suggestion("Horizontal" if horizontal else "Vertical", geo, pos))
    w = d.winner
    if w == S.SKETCH_POINT:
        out.append(Suggestion("Coincident" if vertex else "PointOnObject", d.geo, d.pos))
    elif w == S.MIDPOINT:
        if vertex:
            g = snapper.geometry(d.geo)
            out.append(Suggestion("Symmetric", d.geo) if type(g) is Part.LineSegment else
                       Suggestion("PointOnObject", d.geo, middle=type(g) is Part.ArcOfCircle and d.geo >= 0))
        else:
            _add_tangent_if_touching(snapper, out, d.geo, direction, d.position)
    elif w == S.QUADRANT:
        g = snapper.geometry(d.geo)
        if vertex and g is not None:
            c = I.point_of(g, I.MID)
            out.append(Suggestion("PointOnObject", d.geo))
            if not _tilted(g):
                out.append(Suggestion("Vertical" if I.is_vertical_quadrant(d.position, c) else "Horizontal", d.geo, I.MID))
        elif not vertex:
            _add_tangent_if_touching(snapper, out, d.geo, direction, d.position)
    elif w == S.INTERSECTION:
        if vertex:
            quad = _quadrant_at(snapper, (d.geo, d.geo2), d.position)
            if quad is not None:
                # a crossing that is also a circle's quadrant: SolidWorks keeps the quadrant (on the
                # circle, Vertical/Horizontal to its centre) and leaves the crossing curve alone (tester Entry 9)
                geo, c = quad
                out.append(Suggestion("PointOnObject", geo))
                out.append(Suggestion("Vertical" if I.is_vertical_quadrant(d.position, c) else "Horizontal", geo, I.MID))
            else:
                for geo in (d.geo, d.geo2):
                    if geo in (I.H_AXIS, I.V_AXIS) and not AXIS_RELATIONS:
                        on = _line_on_axis(snapper, geo, d.position, (d.geo, d.geo2)) \
                            if S.intersection_on_axis_line() else None
                        if on is not None:
                            out.append(Suggestion("PointOnObject", on))   # the sketch line lying on the axis
                        continue    # no axis lines in the sketch: no relation to one (as on the axis alone)
                    out.append(Suggestion("PointOnObject", geo))
    elif w == S.LINE_MIDPOINT:
        if vertex:
            out.append(Suggestion("MidpointOf", d.geo, d.pos))
    elif w in (S.SKETCH_CURVE, S.AXIS, S.AXIS_GRID):
        if not vertex:
            if S.is_part_edge(d.geo):
                return out      # resolve_model() adds no Tangent to a model edge: no symbol for one either
            # a circle's rim placed on a sketch curve where it touches it (radius square to a line, centres in
            # line with a circle): Tangent, as at a midpoint or quadrant; anywhere else nothing specific
            _add_tangent_if_touching(snapper, out, d.geo, direction, d.position)
            return out if out else None
        if d.geo in (-1, -2) and not AXIS_RELATIONS:
            # SolidWorks' origin has no axis lines in a sketch: an end level with or plumb over the
            # origin only shows the dotted inference to it, no relation (Beginners-1 0:24-0:33)
            return out
        out.append(Suggestion("PointOnObject", d.geo))
    elif w in (S.FREE, S.GRID, S.AXIS_ALIGN, S.AXIS_ALIGN_GRID, S.ALIGNMENT, S.PARALLEL, S.PERPENDICULAR,
               S.ARC_TANGENT, S.ARC_RADIAL, S.ANGLE_STEP):
        return out if snapper.p.objects else None
    elif w == S.EXTENSION:
        if vertex and snapper.p.extension_adds_relation:
            out.append(Suggestion("PointOnObject", d.geo))
    elif w == S.TANGENT_POINT:
        if vertex:
            out.append(Suggestion("PointOnObject", d.geo))
            if not straight:
                pass        # no line runs to this point (a rectangle's corner, a spline's end): only on the curve
            elif not S.is_part_edge(d.geo):
                # on a model edge SolidWorks keeps the end on the edge (Coincident) and adds no
                # Tangent, even where the line meets it tangent (tester E14B-03, rib line to a crown)
                out.append(Suggestion("Tangent", d.geo, ellipse_tangent_jump=d.ellipse_tangent_jump))
    elif w == S.NORMAL_POINT:
        if vertex:
            out.append(Suggestion("PointOnObject", d.geo))
            if not straight:
                pass        # as at a tangent point: Perpendicular would turn or move the curve
            elif not (no_curve_perpendicular() and type(snapper.geometry(d.geo)) is not Part.LineSegment):
                out.append(Suggestion("Perpendicular", d.geo))
            elif not snapper.axis_band(direction):
                # FwNoCurvePerpendicular, SW GUI read 03 R1: a slanted line ending on a curve along its radius
                # gets the curve's centre On the line (a level or plumb one has the H/V to the centre, G13)
                out.append(Suggestion("CenterOnLine", d.geo))
        else:
            # a circle's rim on the foot of the perpendicular from its centre: the circle touches the curve
            # there, so it is Tangent to it (as at a line's midpoint or a circle's quadrant)
            _add_tangent_if_touching(snapper, out, d.geo, direction, d.position)
    elif w == S.DISABLED:
        return None
    return out  # Suppressed: nothing


def alignment(snapper, direction):
    """The relation of the new element's direction: the direction guide it follows, else the
    horizontal/vertical band."""
    g = snapper.last_direction_guide_along(direction)
    if g is not None:
        t = {G.PARALLEL: "Parallel", G.PERPENDICULAR: "Perpendicular", G.ARC_TANGENT: "Tangent",
             G.ARC_RADIAL: "Perpendicular"}.get(g.kind)
        if g.kind == G.ARC_RADIAL and no_curve_perpendicular():
            return [Suggestion("CenterOnLine", g.geo)]     # FwNoCurvePerpendicular: the centre On the line
        if t:
            return [Suggestion(t, g.geo)]
    band = snapper.axis_band(direction)
    return [Suggestion(band)] if band else []


def _on_line(g, position):
    """True when position lies on the line g or on its extension."""
    if type(g) is not Part.LineSegment:
        return False
    a, b = g.StartPoint, g.EndPoint
    n = math.hypot(b.x - a.x, b.y - a.y)
    if n < 1e-9:
        return False
    off = abs((b.x - a.x) * (position[1] - a.y) - (b.y - a.y) * (position[0] - a.x)) / n
    return off <= 1e-6 * (1.0 + n)


def seek(snapper, position, direction, target):
    """All suggestions for a point of the new element placed at position (the snapped point of
    the last move), direction = the element's direction there, zero when unknown."""
    if S.inference_suppressed():
        return []
    out = []
    d = snapper.last_decision_at(position)
    if d is not None:
        found = from_decision(snapper, d, target, direction)
        if found is not None:
            out.extend(found)
    if G.length(direction) > 1e-8 and target != CURVE:
        found = alignment(snapper, direction)
        if found and found[0].type in ("Horizontal", "Vertical") and \
                (any(s.type in HOLDS for s in out) or (d is not None and d.winner == S.SKETCH_POINT)):
            # the end is held by what is already there (a point, or On a curve): Horizontal/Vertical would
            # have to move that, so the end must be level (plumb) already, whatever the zoom (snap review
            # 11-19, T7d: zoomed out it pulled a point 5 mm; random sessions 12-22: an end on an arc's flank,
            # 0.2 mm off level, pushed the arc and all that hung on it)
            off = abs(direction[1]) if found[0].type == "Horizontal" else abs(direction[0])
            if off > HELD_PULL_MM:
                found = []
        if found and found[0].type == "Parallel" and any(s.type in HOLDS for s in out) and \
                _on_line(snapper.geometry(found[0].geo), position):
            found = []      # drawn along the line itself: both ends are held on it, Parallel says the same again
        out.extend(found)
    unique = []
    for s in out:
        if not any(s.key() == u.key() for u in unique):
            unique.append(s)
    return unique


# --- cleaning up between the two ends of a line ------------------------------------------------
def _circle_of(geometry_of, sug):
    for s in sug:
        if s.type in ("PointOnObject", "Tangent") and s.pos == I.NONE and s.geo != I.GEO_UNDEF \
                and not S.is_part_edge(s.geo):          # no automatic Tangent to a part's edge
            g = geometry_of(s.geo)
            if isinstance(g, (Part.Circle, Part.ArcOfCircle)):
                return s.geo
    return I.GEO_UNDEF


def _own_hv(s):
    """The new line's own Horizontal or Vertical (not one to a point)."""
    return s.type in ("Horizontal", "Vertical") and s.geo == I.GEO_UNDEF and s.pos == I.NONE


def _on_arc(g, p):
    """True when p, a point of g's circle, is on g itself."""
    if not isinstance(g, Part.ArcOfCircle):
        return True
    try:
        return Part.Vertex(App.Vector(p[0], p[1], 0)).distToShape(g.toShape())[0] <= 1e-6 * (1.0 + g.Radius)
    except Exception:
        return False


def _common_tangent(g1, g2, start, end):
    """The line tangent to the circles or arcs g1 and g2 that is nearest to start-end, as its two points of
    contact, or None."""
    c1, c2 = I.point_of(g1, I.MID), I.point_of(g2, I.MID)
    u = (c2[0] - c1[0], c2[1] - c1[1])
    d = G.length(u)
    if d < 1e-7:
        return None
    u = (u[0] / d, u[1] / d)
    best = None
    for s1, s2 in ((1, 1), (-1, -1), (1, -1), (-1, 1)):
        m = (s2 * g2.Radius - s1 * g1.Radius) / d
        if abs(m) >= 1.0:
            continue
        h = math.sqrt(1.0 - m * m)
        for side in (h, -h):
            n = (m * u[0] - side * u[1], m * u[1] + side * u[0])
            a = (c1[0] - s1 * g1.Radius * n[0], c1[1] - s1 * g1.Radius * n[1])
            b = (c2[0] - s2 * g2.Radius * n[0], c2[1] - s2 * g2.Radius * n[1])
            away = G.length((a[0] - start[0], a[1] - start[1])) + G.length((b[0] - end[0], b[1] - end[1]))
            if (best is None or away < best[0]) and _on_arc(g1, a) and _on_arc(g2, b):
                best = (away, a, b)
    return None if best is None else best[1:]


def touching_radius(geometry_of, center, radius, suggestions):
    """The radius of a circle about center that touches the line or circle its rim is Tangent to. The rim was
    clicked up to 2 degrees beside the point of contact (TOUCH_SIN): with that radius the solver would move
    the centre, and what it is tied to."""
    touched = [s.geo for s in suggestions if s.type == "Tangent"]
    g = geometry_of(touched[0]) if len(touched) == 1 else None
    if type(g) is Part.LineSegment:
        a, b = g.StartPoint, g.EndPoint
        n = math.hypot(b.x - a.x, b.y - a.y)
        if n < 1e-9:
            return radius
        exact = [abs((b.x - a.x) * (center[1] - a.y) - (b.y - a.y) * (center[0] - a.x)) / n]
    elif isinstance(g, (Part.Circle, Part.ArcOfCircle)):
        away = math.hypot(g.Center.x - center[0], g.Center.y - center[1])
        exact = [abs(away - g.Radius), away + g.Radius]
    else:
        return radius
    near = min(exact, key=lambda r: abs(r - radius))
    return near if near > 1e-7 and abs(near - radius) <= 0.01 * radius else radius


def prefer_tangent_between_circles(geometry_of, sug1, sug2, start, end, *, virtual_start=False, may_move=True):
    """SolidWorks (video C 11:41, patch 19): a line drawn from one circle to another, about
    tangent to both, is tangent at both ends: where it leaves the circles within 15 degrees of the
    tangent, both ends get Tangent instead of the Vertical/Horizontal to the centre a quadrant
    snap would add. Package 22 (pivot bracket recording): a Horizontal or Vertical line that
    starts or ends on a circle along it (at a quadrant) gets Horizontal + Tangent too, within
    5 degrees. sug1 and sug2 belong to the line's ends start and end and are changed in place.
    Returns the ends, moved onto the tangent where that is needed: a Tangent the line does not meet yet
    would let the solver push the circles, which stay where they are in SolidWorks."""
    unchanged = (start, end)
    circle1, circle2 = _circle_of(geometry_of, sug1), _circle_of(geometry_of, sug2)
    d = (end[0] - start[0], end[1] - start[1])
    n = G.length(d)
    if n < 1e-7 or (circle1 == I.GEO_UNDEF and circle2 == I.GEO_UNDEF):
        return unchanged
    d = (d[0] / n, d[1] / n)

    def held_elsewhere(sug, circle):
        # at a crossing, or on another entity's point: the tangent point is elsewhere on the circle
        return any(s.type in HOLDS and s.geo != circle for s in sug)

    def leaves_by(circle, point):
        """Sine of the angle between the line and the circle's tangent at point (1 when unknown)."""
        c = I.point_of(geometry_of(circle), I.MID)
        radial = (point[0] - c[0], point[1] - c[1])
        rn = G.length(radial)
        return 1.0 if rn < 1e-7 else abs((radial[0] * d[0] + radial[1] * d[1]) / rn)

    def tangent(sug, circle):
        if not any(s.type == "Tangent" and s.geo == circle for s in sug):
            sug.append(Suggestion("Tangent", circle))

    def no_centre(sug, circle):
        sug[:] = [s for s in sug if not (s.type in ("Horizontal", "Vertical") and s.geo == circle and s.pos == I.MID)]

    own = [s for s in sug2 if _own_hv(s)]
    # The previous segment owns a virtual start. A tangent added there cannot replace this line's H/V.
    if circle1 not in (I.GEO_UNDEF, circle2) and circle2 != I.GEO_UNDEF and not virtual_start \
            and not held_elsewhere(sug1, circle1) and not held_elsewhere(sug2, circle2):
        near = math.sin(math.radians(15.0))
        off = leaves_by(circle1, start), leaves_by(circle2, end)
        if max(off) <= near and (may_move or max(off) <= 1e-7):
            both = _common_tangent(geometry_of(circle1), geometry_of(circle2), start, end)
            if both is not None:
                a, b = both
                for sug, circle in ((sug1, circle1), (sug2, circle2)):
                    no_centre(sug, circle)
                    tangent(sug, circle)
                across = abs(b[1] - a[1]) if own and own[0].type == "Horizontal" else abs(b[0] - a[0])
                if own and across > 1e-7 * (1.0 + n):
                    sug2[:] = [s for s in sug2 if not _own_hv(s)]       # the tangent is not level: it would move a circle
                return (a, b)
    if not own:
        return unchanged

    along = 0 if own[0].type == "Horizontal" else 1
    for sug, circle, point, other, first in ((sug1, circle1, start, sug2, True), (sug2, circle2, end, sug1, False)):
        if circle == I.GEO_UNDEF or circle1 == circle2 or held_elsewhere(sug, circle) or (first and virtual_start):
            continue
        off = leaves_by(circle, point)
        if off > math.sin(math.radians(5.0)):
            continue
        if off > 1e-7:
            # beside the quadrant: the level line goes to the tangent there, when its other end is free to follow
            if not may_move or any(s.type in HOLDS for s in other) or (virtual_start and not first):
                continue
            g = geometry_of(circle)
            c = I.point_of(g, I.MID)
            touch = [0.0, 0.0]
            touch[along] = c[along]
            touch[1 - along] = c[1 - along] + math.copysign(g.Radius, point[1 - along] - c[1 - along])
            if not _on_arc(g, touch):
                continue
            shift = touch[1 - along] - point[1 - along]
            start, end = [((p[0], p[1] + shift) if along == 0 else (p[0] + shift, p[1])) for p in (start, end)]
            if first:
                start = tuple(touch)
            else:
                end = tuple(touch)
        keep = S.quadrant_keeps_center() and \
            any(s.type in ("Horizontal", "Vertical") and s.geo == circle and s.pos == I.MID for s in sug)
        if keep:
            # SolidWorks (sw-snap-01 s03): the quadrant's Vertical/Horizontal to the centre stays with
            # the Tangent; the line's own Horizontal/Vertical then says the same thing, so it goes
            # (FreeCAD would report it redundant)
            sug2[:] = [s for s in sug2 if not _own_hv(s)]
        else:
            no_centre(sug, circle)
        tangent(sug, circle)
    return (start, end)


def _level_line(sketch, geo, kind):
    """True when the line geo is held Horizontal (Vertical) by itself: a part's edge that is level, or a line of
    the sketch with that relation."""
    if S.is_part_edge(geo):
        return True             # the new line lies along it and was found level
    return any(c.Type == kind and c.First == geo and int(c.FirstPos) == I.NONE and c.Second == I.GEO_UNDEF
               for c in sketch.Constraints)


def _tangent_at_start(geometry_of, sug1, sug2, virtual_start):
    """A line drawn along the tangent of the circle or arc it starts on: its end suggests the Tangent, but it
    belongs to the start. Line and circle as wholes, with the start on the circle as well, say the same thing
    twice for FreeCAD's solver, and the Tangent the pointer showed was left out."""
    for s in list(sug2):
        if s.type != "Tangent" or s.pos != I.NONE or not isinstance(geometry_of(s.geo), (Part.Circle, Part.ArcOfCircle)):
            continue
        if not any(h.geo == s.geo and (h.type == "PointOnObject" or h.type == "Coincident" and h.pos in START_OR_END)
                   for h in sug1):
            continue
        if virtual_start or any(h.geo == s.geo and h.middle for h in sug1):     # the arc's middle keeps its own relation
            s.at_start = True
            continue
        sug2.remove(s)
        if not any(t.type == "Tangent" and t.geo == s.geo for t in sug1):
            sug1.append(Suggestion("Tangent", s.geo))


def line_relations(sketch, geometry_of, sug1, sug2, start, end, *, virtual_start=False, may_move=True, quiet=False):
    """What a click adds to a new line from start to end, from what its two ends suggest (sug1 and sug2 are
    changed in place). Returns the line's ends and the Horizontal or Vertical a Tangent stands for (SolidWorks
    lists and shows it too; FreeCAD would call it redundant), or None."""
    own = next((s for s in sug2 if _own_hv(s)), None)
    _tangent_at_start(geometry_of, sug1, sug2, virtual_start)
    ends = prefer_tangent_between_circles(geometry_of, sug1, sug2, start, end, virtual_start=virtual_start,
                                          may_move=may_move)
    stands_for = own if own is not None and not any(_own_hv(s) for s in sug2) else None
    _drop_ellipse_direction(sketch, sug1, sug2)
    remove_redundant_hv(sketch, sug1, sug2, geometry_of, ends[0], ends[1], quiet=quiet)
    return ends[0], ends[1], stands_for


def _drop_ellipse_direction(sketch, sug1, sug2):
    """A line between two points of one ellipse (its center, a focus, an axis end) is held on the axis by both: Parallel or
    Perpendicular to one of that ellipse's axes would say the same again, and FreeCAD refuses it."""
    directions = [s for s in sug2 if s.type in ("Parallel", "Perpendicular")]
    points = [next((s for s in sug if s.type == "Coincident"), None) for sug in (sug1, sug2)]
    if not directions or None in points:
        return
    owner = {c.First: c.Second for c in sketch.Constraints if c.Type == "InternalAlignment"}
    ellipses = [owner.get(s.geo, s.geo) for s in points]
    if ellipses[0] == ellipses[1]:
        sug2[:] = [s for s in sug2 if s not in directions or owner.get(s.geo) != ellipses[0]]


def remove_redundant_hv(sketch, sug1, sug2, geometry_of=None, start=None, end=None, *, quiet=False):
    """A Horizontal/Vertical line from the origin or an axis keeps the H/V, not the relation to
    the axis; a line fixed at both ends (externals, origin + axis) gets no H/V, nor does one drawn
    from start to end along a line that is level already. quiet: no note in the status bar."""
    hv = [s.type for s in sug2 if s.type in ("Horizontal", "Vertical")]
    if hv:
        # only the axis the line runs along: a Vertical line ending on the X axis keeps both
        along = -1 if hv[0] == "Horizontal" else -2
        on_axis = lambda s: s.type == "PointOnObject" and s.geo == along and s.pos == I.NONE
        sug1[:] = [s for s in sug1 if not on_axis(s)]
        sug2[:] = [s for s in sug2 if not on_axis(s)]
    if not sug1 or not sug2:
        return

    def detect(sug):
        ext = orig = axis = False
        for s in sug:
            if s.type == "Coincident" and not ext:
                ext = s.geo < 0 or S.is_model_geo(s.geo)
                orig = s.geo == -1 and s.pos == I.START
                if s.geo >= 0:
                    # a sketch point already joined to an external or the origin
                    for c in sketch.Constraints:
                        if c.Type != "Coincident":
                            continue
                        pts = ((c.First, c.FirstPos), (c.Second, c.SecondPos))
                        if (s.geo, s.pos) in pts:
                            other = pts[1] if pts[0] == (s.geo, s.pos) else pts[0]
                            ext = ext or other[0] < 0
                            orig = orig or (other[0] == -1 and other[1] == I.START)
            elif s.type == "PointOnObject" and not axis:
                axis = s.geo in (-1, -2) and s.pos == I.NONE
        return ext, orig, axis

    def _along_a_level_line():
        """Both ends held on one line that is level by itself: the new line cannot be anything else."""
        if geometry_of is None or start is None or not any(_own_hv(s) for s in sug2):
            return False

        def held_there(o, line):        # a point that cannot leave the line: tied to it, or fixed on a part's edge
            return o.type in HOLDS and o.geo == line or \
                o.type == "Coincident" and S.is_part_edge(line) and (S.is_part_edge(o.geo) or o.geo == I.ROOT)

        for sug, other, far in ((sug1, sug2, end), (sug2, sug1, start)):
            for s in sug:
                if s.type in ("PointOnObject", "Symmetric") and s.pos == I.NONE and s.geo not in (I.GEO_UNDEF, I.H_AXIS, I.V_AXIS) \
                        and any(held_there(o, s.geo) for o in other) and _on_line(geometry_of(s.geo), far) \
                        and _level_line(sketch, s.geo, next(o.type for o in sug2 if _own_hv(o))):
                    return True
        return False

    if not hv:
        return
    e1, o1, a1 = detect(sug1)
    e2, o2, a2 = detect(sug2)
    if (e1 and e2) or (o1 and a2) or (o2 and a1) or _along_a_level_line():
        for s in list(sug2):
            if s.type in ("Horizontal", "Vertical"):
                if not quiet:
                    note_skipped(s.type)
                sug2.remove(s)


# --- from suggestions to constraints ------------------------------------------------------------
class Pending:
    """A constraint to add: type, first, first_pos, second, second_pos, third, third_pos."""
    __slots__ = ("type", "first", "first_pos", "second", "second_pos", "third", "third_pos")

    def __init__(self, type, first=I.GEO_UNDEF, first_pos=I.NONE, second=I.GEO_UNDEF, second_pos=I.NONE,
                 third=I.GEO_UNDEF, third_pos=I.NONE):
        self.type, self.first, self.first_pos = type, first, first_pos
        self.second, self.second_pos, self.third, self.third_pos = second, second_pos, third, third_pos

    def involves(self, geo):
        return geo in (self.first, self.second, self.third)

    def to_constraint(self):
        t = self.type
        if t in ("Horizontal", "Vertical") and self.second == I.GEO_UNDEF:
            return Sketcher.Constraint(t, self.first)
        if t == "Perpendicular" and self.first_pos in START_OR_END:
            return Sketcher.Constraint(t, self.first, self.first_pos, self.second)
        if t in ("Parallel", "Perpendicular", "Equal"):
            return Sketcher.Constraint(t, self.first, self.second)
        if t == "Symmetric":
            return Sketcher.Constraint(t, self.first, self.first_pos, self.second, self.second_pos, self.third, self.third_pos)
        if t == "PointOnObject":
            return Sketcher.Constraint(t, self.first, self.first_pos, self.second)
        if t == "Tangent":
            if self.third != I.GEO_UNDEF:
                return Sketcher.Constraint("TangentViaPoint", self.first, self.second, self.third, self.third_pos)
            if self.first_pos != I.NONE and self.second_pos != I.NONE:
                return Sketcher.Constraint(t, self.first, self.first_pos, self.second, self.second_pos)
            if self.first_pos != I.NONE:
                return Sketcher.Constraint(t, self.first, self.first_pos, self.second)
            return Sketcher.Constraint(t, self.first, self.second)
        return Sketcher.Constraint(t, self.first, self.first_pos, self.second, self.second_pos)

    def __repr__(self):
        return "Pending(%s %s:%s %s:%s %s:%s)" % (self.type, self.first, self.first_pos, self.second,
                                                 self.second_pos, self.third, self.third_pos)


def _curve_tangent_on():
    try:
        from . import guides
        return guides.curve_tangent_on()
    except Exception:
        return False


def generate(pending, suggestions, geo1, pos1, geometry_of):
    """Append the constraints for suggestions on point pos1 of the new element geo1 to pending
    (generateOneAutoConstraintFromSuggestion). geometry_of(geo) gives sketch geometry."""
    for s in suggestions:
        geo2, pos2 = s.geo, s.pos
        g1, p1 = geo1, pos1
        t = s.type
        if t == "Coincident":
            if p1 == I.NONE:
                continue
            tan = None
            if p1 in START_OR_END and pos2 in START_OR_END:
                tan = next((c for c in pending if c.type == "Tangent" and c.first == g1 and c.second == geo2), None)
            if tan is not None:
                tan.first_pos, tan.second_pos = p1, pos2
            else:
                pending.append(Pending("Coincident", g1, p1, geo2, pos2))
        elif t == "PointOnObject":
            if p1 == I.NONE:
                g1, geo2 = geo2, g1
                p1, pos2 = pos2, p1
            tan = None
            if p1 in START_OR_END:
                tan = next((c for c in pending if c.type == "Tangent" and c.involves(g1) and c.involves(geo2)), None)
            if tan is not None:
                if tan.first != g1:
                    tan.first, tan.second = tan.second, tan.first
                tan.first_pos = p1
            else:
                pending.append(Pending("PointOnObject", g1, p1, geo2))
        elif t == "CenterOnLine":
            # FwNoCurvePerpendicular: the new line runs along the curve's radius: its centre On the line
            if geo2 == I.GEO_UNDEF or g1 == I.GEO_UNDEF or geo2 == g1 \
                    or type(geometry_of(g1)) is not Part.LineSegment:
                continue
            if not any(c.type == "PointOnObject" and c.first == geo2 and c.first_pos == I.MID and c.second == g1
                       for c in pending):
                pending.append(Pending("PointOnObject", geo2, I.MID, g1))
        elif t == "Symmetric":
            pending.append(Pending("Symmetric", geo2, I.START, geo2, I.END, g1, p1))
        elif t == "MidpointOf":
            # the point (geo2, pos2) sits at the middle of the new line g1
            pending.append(Pending("Symmetric", g1, I.START, g1, I.END, geo2, pos2))
        elif t in ("Horizontal", "Vertical"):
            if pos2 != I.NONE:
                if p1 == I.NONE or geo2 == I.GEO_UNDEF or (geo2 == g1 and pos2 == p1):
                    continue
                pending.append(Pending(t, g1, p1, geo2, pos2))
            else:
                pending.append(Pending(t, geo2 if geo2 != I.GEO_UNDEF else g1))
        elif t in ("Parallel", "Perpendicular"):
            if geo2 == I.GEO_UNDEF or g1 == I.GEO_UNDEF or geo2 == g1:
                continue
            if (t == "Perpendicular" and p1 in START_OR_END
                    and isinstance(geometry_of(g1), Part.LineSegment)
                    and isinstance(geometry_of(geo2), (Part.Ellipse, Part.ArcOfEllipse))):
                # The endpoint form enforces contact and normal direction
                # together. Edge-to-edge perpendicular is not equivalent.
                contact = next((c for c in pending if c.type == "PointOnObject" and c.first == g1
                                and c.first_pos == p1 and c.second == geo2), None)
                if contact is not None:
                    contact.type = "Perpendicular"
                    continue
            pending.append(Pending(t, g1, I.NONE, geo2))
        elif t == "Tangent":
            geom1, geom2 = geometry_of(g1), geometry_of(geo2)
            if geom1 is None or geom2 is None:
                continue
            conic = (Part.Ellipse, Part.ArcOfEllipse, Part.ArcOfParabola, Part.ArcOfHyperbola)
            if isinstance(geom1, conic) or isinstance(geom2, conic):
                # A Quick Snap can finish before the tool commits. Only
                # promote the contact on the endpoint that actually jumped.
                if (s.ellipse_tangent_jump and p1 in START_OR_END and isinstance(geom1, Part.LineSegment)
                        and isinstance(geom2, (Part.Ellipse, Part.ArcOfEllipse))):
                    contact = next((c for c in pending if c.type == "PointOnObject" and c.first == g1
                                    and c.first_pos == p1 and c.second == geo2), None)
                    if contact is not None:
                        contact.type = "Tangent"
                    continue
                # FwTangentSnapCurves: a line end snapped onto an ellipse's or a conic's tangent point gets
                # endpoint-to-curve Tangent (FreeCAD solves that one); edge-to-edge stays left out
                on_end = next((c for c in pending if c.type == "PointOnObject" and c.involves(g1) and c.involves(geo2)
                               and c.first_pos in START_OR_END), None)
                if on_end is not None and _curve_tangent_on():
                    on_end.type = "Tangent"
                continue  # otherwise it needs an intermediate element: left to FreeCAD's own tools
            if s.at_start:
                pending.append(Pending("Tangent", g1, I.NONE, geo2, I.NONE, g1, I.START))
                continue
            coincident = next((c for c in pending if c.type == "Coincident" and c.first == g1 and c.second == geo2), None)
            on_object = next((c for c in pending if c.type == "PointOnObject" and c.involves(g1) and c.involves(geo2)), None)
            circles = (Part.Circle, Part.ArcOfCircle)
            if coincident is not None and coincident.first_pos in START_OR_END and coincident.second_pos in START_OR_END:
                coincident.type = "Tangent"
            elif on_object is not None and on_object.first_pos in START_OR_END:
                on_object.type = "Tangent"
            elif coincident is not None and coincident.first_pos == I.MID and coincident.second_pos == I.MID \
                    and isinstance(geom1, circles) and isinstance(geom2, circles):
                pending.append(Pending("Equal", g1, I.NONE, geo2))
            else:
                pending.append(Pending("Tangent", g1, I.NONE, geo2))


def resolve_model(snapper, suggestions):
    """Replace model snap targets in suggestions with external references (added as needed)."""
    out = []
    for s in suggestions:
        if S.is_model_geo(s.geo):
            if s.type == "Tangent":
                # SolidWorks adds no automatic Tangent to a model edge: an end on it is Coincident
                # (on the edge) even where the line meets it tangent (tester E14B-03)
                continue
            r = snapper.resolve_model_reference(s.geo, s.pos)
            if r is None:
                continue
            s = Suggestion(s.type, r[0], r[1])
        out.append(s)
    return out


def _problem(sketch):
    return bool(sketch.RedundantConstraints) or bool(sketch.ConflictingConstraints) \
        or bool(getattr(sketch, "PartiallyRedundantConstraints", []))


COLLAPSE_MM = 1e-6


def _sweep(g):
    """An arc's sweep in radians (a full circle: 2 pi)."""
    if isinstance(g, Part.ArcOfCircle):
        return abs(g.LastParameter - g.FirstParameter)
    return 6.283185307179586


def _sound_entities(sketch):
    """Indexes of the lines with a length and the circles and arcs with a radius."""
    out = set()
    try:
        for i, g in enumerate(sketch.Geometry):
            if isinstance(g, Part.LineSegment):
                if (g.EndPoint - g.StartPoint).Length > COLLAPSE_MM:
                    out.add(i)
            elif isinstance(g, (Part.Circle, Part.ArcOfCircle)):
                if g.Radius > COLLAPSE_MM and _sweep(g) > 1e-9 \
                        and not (isinstance(g, Part.ArcOfCircle) and _sweep(g) >= 6.283185307179586 - 1e-9):
                    out.add(i)
    except Exception:
        pass
    return out


def _collapsed(sketch, sound):
    """True when an entity of sound is now a point (zero length or radius)."""
    if not sound:
        return False
    try:
        geos = sketch.Geometry
        for i in sound:
            if i >= len(geos):
                continue
            g = geos[i]
            if isinstance(g, Part.LineSegment):
                if (g.EndPoint - g.StartPoint).Length <= COLLAPSE_MM:
                    return True
            elif isinstance(g, (Part.Circle, Part.ArcOfCircle)) and (g.Radius <= COLLAPSE_MM or _sweep(g) <= 1e-9
                                                                     or (isinstance(g, Part.ArcOfCircle) and _sweep(g) >= 6.283185307179586 - 1e-9)):
                # a point, or an arc whose ends met: no sweep left, or (the solver may go either
                # way from the same start, review 1119 perf3) a whole turn
                return True
    except Exception:
        return False
    return False


SIZE_OFF_MM = 1e-3


def _sizes_off(sketch):
    """Indexes of the driving lengths and radii that the geometry does not meet. The solver can say
    "solved" for a relation that cannot hold: the sizes then stand a little off (0.01 to 0.2 mm)."""
    out = set()
    try:
        geos = sketch.Geometry
        for i, c in enumerate(sketch.Constraints):
            if c.Type not in ("Distance", "DistanceX", "DistanceY", "Radius", "Diameter") or not c.Driving:
                continue
            try:
                now = _size_now(sketch, geos, c)
            except Exception:
                continue        # not a size that is read here
            if now is not None and abs(now - abs(c.Value)) > SIZE_OFF_MM:
                out.add(i)
    except Exception as error:
        App.Console.PrintLog("fwsketch: sizes not read: %s\n" % error)
    return out


def _size_now(sketch, geos, c):
    """The length or radius of size c as the geometry has it, None for a kind that is not read."""
    if c.Type in ("Radius", "Diameter"):
        g = geos[c.First] if 0 <= c.First < len(geos) else None
        if not isinstance(g, (Part.Circle, Part.ArcOfCircle)):
            return None
        return g.Radius * (2.0 if c.Type == "Diameter" else 1.0)
    if c.FirstPos == I.NONE:
        if c.Second != I.GEO_UNDEF or not 0 <= c.First < len(geos) or not isinstance(geos[c.First], Part.LineSegment):
            return None
        a, b = geos[c.First].StartPoint, geos[c.First].EndPoint
    elif c.SecondPos != I.NONE:
        a, b = sketch.getPoint(c.First, c.FirstPos), sketch.getPoint(c.Second, c.SecondPos)
    elif c.Second == I.GEO_UNDEF:
        a, b = App.Vector(), sketch.getPoint(c.First, c.FirstPos)
    elif c.Type == "Distance" and 0 <= c.Second < len(geos) and isinstance(geos[c.Second], Part.LineSegment):
        line = geos[c.Second]
        along = line.EndPoint - line.StartPoint
        if along.Length <= COLLAPSE_MM:
            return None
        return abs((sketch.getPoint(c.First, c.FirstPos) - line.StartPoint).cross(along).z) / along.Length
    else:
        return None
    return abs(b.x - a.x) if c.Type == "DistanceX" else abs(b.y - a.y) if c.Type == "DistanceY" else (b - a).Length


def _settled(sketch, sizes_before):
    """Solves until the sizes hold, four times at most: with a relation that can hold, the first solve can stop a little
    short of the sizes too, and the next one gets there. Returns the last solve's answer."""
    code = sketch.solve()
    for _again in range(3):
        if code < 0 or not _sizes_off(sketch) - sizes_before:
            break
        code = sketch.solve()
    return code


def _put_back(sketch, shape):
    """After a relation was taken out again: the geometry as it was before it went in (the solver may
    have moved it on the way: an arc closed to no sweep, a rectangle shrunk), then solved."""
    try:
        if shape is not None and len(shape) == len(sketch.Geometry):
            sketch.Geometry = shape
    except Exception as error:
        App.Console.PrintLog("fwsketch: shape not put back: %s\n" % error)
    sketch.solve()


def _readings(sketch):
    return (frozenset(sketch.RedundantConstraints), frozenset(sketch.ConflictingConstraints),
            frozenset(getattr(sketch, "PartiallyRedundantConstraints", []) or []))


def add_without_redundancy(sketch, pending, avoid_redundant=True):
    """Add the pending constraints one by one; one the solver reports redundant (a repeat) is
    removed again quietly, one that conflicts, or that makes a sound sketch unsound (the solver
    may blame an older constraint for the repeat), is removed with package 37's box. Returns
    the number kept (removeRedundantAutoConstraints + overDefines)."""
    if not pending:
        return 0
    first = sketch.ConstraintCount
    kept = _add_pending(sketch, pending, avoid_redundant)
    if kept:
        from . import helpers as H
        H.name_intersections(sketch, first)      # fix279: SolidWorks' Intersection, one relation
    return kept


def _add_pending(sketch, pending, avoid_redundant):
    if not avoid_redundant:
        for c in pending:
            sketch.addConstraint(c.to_constraint())
        return len(pending)
    if _add_all_at_once(sketch, pending):
        return len(pending)
    kept = 0
    for c in pending:
        solved = sketch.solve()
        had_problem = _problem(sketch)
        sound = _sound_entities(sketch)
        shape_before = sketch.Geometry
        before = sketch.ConstraintCount
        sizes_before = _sizes_off(sketch)
        try:
            sketch.addConstraint(c.to_constraint())
        except Exception as error:      # a pairing FreeCAD refuses outright: no relation, no fuss
            App.Console.PrintLog("fwsketch: automatic %s left out: %s\n" % (c.type, error))
            continue
        if sketch.ConstraintCount == before:
            continue
        code = _settled(sketch, sizes_before)
        index = before + 1  # the solver numbers constraints from 1
        # a relation FreeCAD cannot hold between these two entities (Perpendicular between a spline
        # and an arc as whole curves: "malformed", solve() -5) or one that breaks the solver (-1):
        # the sketch would stop solving for good, so it goes again, quietly
        if index in getattr(sketch, "MalformedConstraints", []) or (solved >= 0 and code in (-1, -5)):
            sketch.delConstraint(before)
            _put_back(sketch, shape_before)
            App.Console.PrintLog("fwsketch: automatic %s left out: FreeCAD cannot hold it here (solve %s)\n" % (c.type, code))
            continue
        if code >= 0 and _collapsed(sketch, sound):
            # the solver holds it only by shrinking an entity to a point (a rectangle corner dropped
            # on the opposite side's midpoint: every side zero length). SolidWorks refuses such a
            # relation (zero-length entity): it is left out with the over-define note
            sketch.delConstraint(before)
            _put_back(sketch, shape_before)
            App.Console.PrintLog("fwsketch: automatic %s left out: it shrinks an entity to a point\n" % c.type)
            note_skipped(c.type, ask=True)
            continue
        if code >= 0 and _sizes_off(sketch) - sizes_before:
            # it cannot hold together with the sizes (a corner dropped on the offset of its own outline):
            # the solver calls it solved and leaves the sizes a little off. It goes, with the over-define note
            sketch.delConstraint(before)
            _put_back(sketch, shape_before)
            App.Console.PrintLog("fwsketch: automatic %s left out: the sizes do not hold with it\n" % c.type)
            note_skipped(c.type, ask=True)
            continue
        redundant = index in sketch.RedundantConstraints or index in getattr(sketch, "PartiallyRedundantConstraints", [])
        conflicting = index in sketch.ConflictingConstraints
        over_defines = not had_problem and _problem(sketch) and not redundant and not conflicting
        if redundant or conflicting or over_defines:
            sketch.delConstraint(before)
            _put_back(sketch, shape_before)
            note_skipped(c.type, ask=conflicting or over_defines)
        else:
            kept += 1
    mark_solved(sketch)
    return kept


def _add_all_at_once(sketch, pending):
    """All the pending constraints in one add and one solve (review 1119 perf3: a solve costs
    about 0.3 s in a 960-relation sketch, and the one-by-one way below takes two a relation).
    They stay when FreeCAD takes them all, the solver names none of them, its other readings are
    as at the last solve, none is malformed and nothing shrank to a point: then the one-by-one
    way keeps each of them too. Otherwise they go again, the geometry is put back as it was, and
    False sends the caller to the one-by-one way."""
    first = sketch.ConstraintCount
    before = _readings(sketch)       # from the last solve (tools solve after each action)
    if any(before):
        return False                 # a sketch with a problem already: the one-by-one way sorts it out
    sound = _sound_entities(sketch)
    shape_before = sketch.Geometry
    sizes_before = _sizes_off(sketch)
    try:
        sketch.addConstraint([c.to_constraint() for c in pending])
    except Exception as error:
        App.Console.PrintLog("fwsketch: automatic relations one by one: %s\n" % error)
    if sketch.ConstraintCount != first + len(pending):
        if sketch.ConstraintCount > first:
            sketch.delConstraints(list(range(first, sketch.ConstraintCount)))
            _put_back(sketch, shape_before)
        return False
    sketch.solve()
    code = _settled(sketch, sizes_before)   # read twice: right after an add one solve can still report the sketch as it was
    after = _readings(sketch)
    new = set(range(first + 1, first + len(pending) + 1))   # the solver numbers from 1
    if code not in (-1, -5) and after == before and not new & set().union(*after) \
            and not getattr(sketch, "MalformedConstraints", []) and not _collapsed(sketch, sound) \
            and not _sizes_off(sketch) - sizes_before:
        mark_solved(sketch)
        return True
    sketch.delConstraints(list(range(first, sketch.ConstraintCount)))
    _put_back(sketch, shape_before)
    return False


_SOLVED = {}


def mark_solved(sketch):
    """Note that the sketch was just solved as it stands (its geometry and relation counts)."""
    _SOLVED[sketch.FullName] = (sketch.GeometryCount, sketch.ConstraintCount)


def still_solved(sketch):
    """True when the sketch was solved by mark_solved's caller and nothing was added since."""
    return _SOLVED.pop(sketch.FullName, None) == (sketch.GeometryCount, sketch.ConstraintCount)
