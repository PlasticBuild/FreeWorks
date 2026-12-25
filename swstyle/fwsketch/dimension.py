# SPDX-License-Identifier: LGPL-2.1-or-later
"""Smart Dimension on stock FreeCAD: the port of DrawSketchHandlerDimension (CommandConstraints.cpp)
with the FreeWorks packages 06 (a cancelled value box keeps the dimension; over-defining = driven),
11 (the part's edges and corners can be picked, highlighted under the pointer), 12 (two picks make
the dimension, the next click places it wherever it lands; the Modify box) and 12b (the "Make
Dimension Driven?" question).

Picks come from FreeCAD's own preselection (the mouse moves pass through to it while this tool
runs); a click with nothing of the sketch under the pointer takes the part's corner or edge within
the snap radius, through an external reference. The dimension exists in the sketch from the moment
the picks make one, inside an open "Dimension" transaction, and follows the pointer (the label
distance and position as ViewProviderSketch::moveConstraint computes them); M cycles the kinds a
pick set offers. The placing click commits, asks about an over-defining dimension and opens the
Modify box."""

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
import struct

import FreeCAD as App
import FreeCADGui as Gui
import Part
import Sketcher

from PySide import QtCore, QtGui, QtWidgets

from . import inference as I
from . import snap as S
from . import model as M
from . import modelpick
from . import overdefined
from . import placepick
from . import geom
from . import holdstill
from . import toolbase as TB
from .toolbase import SketchTool, param_bool, continuous_mode
from . import modifybox as MB
from .cursor import ToolCursor

V = App.Vector
SKETCHER_GROUP = "User parameter:BaseApp/Preferences/Mod/Sketcher"
DIMENSIONING_GROUP = "User parameter:BaseApp/Preferences/Mod/Sketcher/dimensioning"
SNAP_GROUP = "User parameter:BaseApp/Preferences/Mod/Sketcher/Snap"

POINT, LINE, CIRCLE, ELLIPSE, SPLINE = "point", "line", "circle", "ellipse", "spline"
KINDS = (POINT, LINE, CIRCLE, ELLIPSE, SPLINE)
FIRST, SECOND, THIRD, FOURTH, FIFTH, RESET = range(6)      # AvailableConstraint
NO_SPECIAL, LINE_OR_POINTS_DISTANCE, BLOCK = range(3)      # SpecialConstraint
UNDEF = I.GEO_UNDEF
CONFUSION = 1e-7
DIMENSIONAL = MB.DIMENSIONAL
_LENGTHS = ("Distance", "DistanceX", "DistanceY")
RIGHT_CLICK_LOCK = "FwDimRightClickLock"   # General group, on (sketchoptions.SW_GENERAL_ON)


def right_click_lock_on():
    """SOLIDWORKS Locking Dimensions: while a linear dimension is being placed, a right-click
    locks its orientation (horizontal, vertical or aligned); an angle keeps the angle it shows
    (its quadrant). The text then moves freely and a click places it; a second right-click
    unlocks. The pointer shows a mouse with a padlock while a right-click does this
    (User parameter .../Sketcher/General, FwDimRightClickLock; Options > Sketch)."""
    return param_bool(TB.GENERAL_GROUP, RIGHT_CLICK_LOCK, False)


CONCENTRIC_DISTANCE = "FwDimConcentricCircles"   # General group, on by default


def concentric_distance_on():
    """SOLIDWORKS: Smart Dimension on two concentric circles or arcs gives the radial distance
    between them (the difference of the radii). On by default (User parameter
    .../Sketcher/General, FwDimConcentricCircles; Options > Sketch)."""
    return param_bool(TB.GENERAL_GROUP, CONCENTRIC_DISTANCE, False)



def _relation_glyph(sketch, sub):
    """True when sub (ConstraintN) is a relation, not a dimension."""
    try:
        index = int(sub[10:]) - 1
        if index < 0:
            return False
        c = sketch.Constraints[index]
    except Exception:
        return False
    return c.Type not in DIMENSIONAL

class Pick:
    """A sketch point or curve, with the original model target for an automatic reference."""
    __slots__ = ("geo", "pos", "name", "model", "shift", "at")

    def __init__(self, geo, pos, name, model=None):
        self.geo, self.pos, self.name, self.model = geo, pos, name, model
        self.shift, self.at = False, None     # Shift held at the pick (arcs: Min/Max), where it was

    def same(self, other):
        return (self.geo, self.pos) == (other.geo, other.pos)

    def __repr__(self):
        return "Pick(%s, %s, %s)" % (self.geo, self.pos, self.name)


# --- geometry -------------------------------------------------------------------------------------
def geometry_of(sketch, geo):
    """SketchObject::getGeometry: sketch geometry, the axes (external 0 and 1) and references."""
    try:
        if geo >= 0:
            return sketch.Geometry[geo]
        if geo == I.H_AXIS:
            return sketch.ExternalGeo[0]
        if geo == I.V_AXIS:
            return sketch.ExternalGeo[1]
        return sketch.ExternalGeo[-geo - 1]
    except Exception:
        return None


def kind_of(sketch, geo, pos):
    if pos != I.NONE:
        return POINT
    g = geometry_of(sketch, geo)
    if isinstance(g, Part.LineSegment):
        return LINE
    if isinstance(g, (Part.Circle, Part.ArcOfCircle)):
        return CIRCLE
    if isinstance(g, (Part.Ellipse, Part.ArcOfEllipse, Part.ArcOfHyperbola, Part.ArcOfParabola)):
        return ELLIPSE
    if isinstance(g, Part.BSplineCurve):
        return SPLINE
    return None


def is_circle(g):
    return isinstance(g, Part.Circle)


def is_arc(g):
    return isinstance(g, Part.ArcOfCircle)


def is_line(g):
    return isinstance(g, Part.LineSegment)


def has_block(sketch, geo):
    return any(c.Type == "Block" and c.First == geo for c in sketch.Constraints)


def is_fixed(sketch, geo):
    """isPointOrSegmentFixed: blocked, or not sketch geometry (axes, origin, references)."""
    return geo != UNDEF and (has_block(sketch, geo) or geo <= I.ROOT)


def both_fixed(sketch, geo1, geo2):
    return geo1 != UNDEF and geo2 != UNDEF and is_fixed(sketch, geo1) and is_fixed(sketch, geo2)


def point_of(sketch, geo, pos):
    p = sketch.getPoint(geo, pos)
    return (p.x, p.y)


def point_line_distance(pnt, line):
    p1, p2 = line.StartPoint, line.EndPoint
    d = p2 - p1
    if d.Length < 1e-12:
        return 0.0
    return abs(-pnt[0] * d.y + pnt[1] * d.x + p1.x * p2.y - p2.x * p1.y) / d.Length


def distance_value(sketch, geo1, pos1, geo2, pos2):
    """The measured value of a Distance between the two picks (createDistanceConstrain), and the
    constraint to add; None when the pair has no distance."""
    if pos1 != I.NONE and pos2 == I.NONE:
        pnt = point_of(sketch, geo1, pos1)
        g = geometry_of(sketch, geo2)
        if is_line(g):
            value = point_line_distance(pnt, g)
        elif is_circle(g) or is_arc(g):
            value = abs((g.Center - V(pnt[0], pnt[1], 0)).Length - g.Radius)
        else:
            return None
        return value, Sketcher.Constraint("Distance", geo1, pos1, geo2, value)
    if pos1 == I.NONE and pos2 == I.NONE:
        g1, g2 = geometry_of(sketch, geo1), geometry_of(sketch, geo2)
        if (is_circle(g1) or is_arc(g1)) and is_line(g2):
            value = abs(point_line_distance((g1.Center.x, g1.Center.y), g2) - g1.Radius)
        elif (is_circle(g1) or is_arc(g1)) and (is_circle(g2) or is_arc(g2)):
            r1, r2 = g1.Radius, g2.Radius
            between = (g1.Center - g2.Center).Length
            if between >= r1 and between >= r2:
                value = between - r1 - r2
            else:
                value = max(r1, r2) - min(r1, r2) - between
        else:
            return None
        return value, Sketcher.Constraint("Distance", geo1, geo2, value)
    p1, p2 = sketch.getPoint(geo1, pos1), sketch.getPoint(geo2, pos2)
    value = (p2 - p1).Length
    return value, Sketcher.Constraint("Distance", geo1, pos1, geo2, pos2, value)


def _cross(a, b):
    return a.x * b.y - a.y * b.x


def angle_for_pointer(sketch, geo1, geo2, p):
    """SolidWorks' angle placement: the angle between two lines in the quadrant the pointer is in,
    as (geo, pos, geo, pos, angle) for FreeCAD's Angle (measured counterclockwise from the first
    line's direction away from pos to the second's); None for parallel lines."""
    g1, g2 = geometry_of(sketch, geo1), geometry_of(sketch, geo2)
    if not is_line(g1) or not is_line(g2):
        return None
    d1, d2 = g1.EndPoint - g1.StartPoint, g2.EndPoint - g2.StartPoint
    den = _cross(d1, d2)
    if abs(den) < 1e-12 or d1.Length < 1e-12 or d2.Length < 1e-12:
        return None
    t = _cross(g2.StartPoint - g1.StartPoint, d2) / den
    s = g1.StartPoint + d1 * t
    u = V(p[0], p[1], 0) - s
    if u.Length < 1e-9:
        return None
    for a in (1, -1):
        for b in (1, -1):
            v1, v2 = d1 * a, d2 * b
            first, second = ((geo1, a, v1), (geo2, b, v2)) if _cross(v1, v2) > 0 else ((geo2, b, v2), (geo1, a, v1))
            f, g = first[2], second[2]
            if _cross(f, u) >= 0 and _cross(u, g) >= 0:
                angle = math.atan2(_cross(f, g), f.x * g.x + f.y * g.y)
                return (first[0], I.START if first[1] > 0 else I.END,
                        second[0], I.START if second[1] > 0 else I.END, angle)
    return None


def calculate_angle(sketch, geo1, geo2):
    """calculateAngle: (geo1, pos1, geo2, pos2, angle) between two lines, the ends nearest their
    crossing; angle 0.0 for parallel lines apart; None when not two lines."""
    g1, g2 = geometry_of(sketch, geo1), geometry_of(sketch, geo2)
    if not is_line(g1) or not is_line(g2):
        return None
    p1 = (g1.StartPoint, g1.EndPoint)
    p2 = (g2.StartPoint, g2.EndPoint)
    d1 = p1[1] - p1[0]
    d2 = p2[1] - p2[0]
    den = d1.x * d2.y - d1.y * d2.x
    if abs(den) > 1e-12:
        t = ((p2[0].x - p1[0].x) * d2.y - (p2[0].y - p1[0].y) * d2.x) / den
        s = p1[0] + d1 * t
        pos1 = I.START if (s - p1[0]).Length < (s - p1[1]).Length else I.END
        pos2 = I.START if (s - p2[0]).Length < (s - p2[1]).Length else I.END
    else:
        best = None
        for i in (0, 1):
            for j in (0, 1):
                dd = (p1[i] - p2[j]).Length
                if best is None or dd < best:
                    best = dd
                    pos1 = I.END if i else I.START
                    pos2 = I.END if j else I.START
    dir1 = d1 if pos1 == I.START else -d1
    dir2 = d2 if pos2 == I.START else -d2
    cross = dir1.cross(dir2)
    if cross.Length < 1e-10:
        dist = (p1[0] - p2[0]).cross(dir1)
        if dist.Length ** 2 > 1e-10:
            return geo1, pos1, geo2, pos2, 0.0
    angle = math.atan2(dir1.x * dir2.y - dir1.y * dir2.x, dir1.y * dir2.y + dir1.x * dir2.x)
    if angle < 0:
        angle = -angle
        geo1, geo2 = geo2, geo1
        pos1, pos2 = pos2, pos1
    for c in sketch.Constraints:
        if c.Type == "Perpendicular" and c.FirstPos == I.NONE and c.SecondPos == I.NONE and c.Third == UNDEF \
                and {c.First, c.Second} == {geo1, geo2}:
            angle = math.pi / 2
            break
    return geo1, pos1, geo2, pos2, angle


def distance_type_for(pnt1, pnt2, pos):
    """updateDistanceType: which of DistanceX, DistanceY, Distance the pointer position asks for
    between the two points (None when it stays)."""
    min_x, max_x = min(pnt1[0], pnt2[0]), max(pnt1[0], pnt2[0])
    min_y, max_y = min(pnt1[1], pnt2[1]), max(pnt1[1], pnt2[1])
    x, y = pos
    inside_x = min_x < x < max_x
    inside_y = min_y < y < max_y
    if inside_x != inside_y:
        kind = "DistanceX" if inside_x else "DistanceY"
        # fix291-v2 (Triple Clamp detail B): over or beside a slanted line, SolidWorks gives its aligned length
        # while the pointer is out square to it, and the horizontal / vertical one while it is out straight up
        # or down / to the side: whichever way is nearer the pointer's way out from the middle.
        # FreeCAD's box rule alone made a DistanceX square below a 22 deg line.
        dx, dy = pnt2[0] - pnt1[0], pnt2[1] - pnt1[1]
        angle = math.degrees(math.atan2(dy, dx)) % 180.0
        if dx * dx + dy * dy > 1e-12 and 1.0 < angle % 90.0 < 89.0:
            mx, my = (pnt1[0] + pnt2[0]) / 2.0, (pnt1[1] + pnt2[1]) / 2.0
            way = math.degrees(math.atan2(y - my, x - mx)) % 180.0

            def apart(a, b):
                d = abs(a - b) % 180.0
                return min(d, 180.0 - d)
            square = apart(way, angle + 90.0)
            if square < apart(way, 90.0 if inside_x else 0.0):
                return "Distance"
        return kind
    if not inside_x and not inside_y:
        # fix303 (Interface gasket, slot Y from hole): out past a corner of a slanted pair, SolidWorks gives the
        # dimension whose way out is nearest the pointer's way out from the middle: to the side the vertical
        # one, straight up or down the horizontal one, square to the pair the aligned one.
        dx, dy = pnt2[0] - pnt1[0], pnt2[1] - pnt1[1]
        angle = math.degrees(math.atan2(dy, dx)) % 180.0
        if dx * dx + dy * dy > 1e-12 and 1.0 < angle % 90.0 < 89.0:
            mx, my = (pnt1[0] + pnt2[0]) / 2.0, (pnt1[1] + pnt2[1]) / 2.0
            way = math.degrees(math.atan2(y - my, x - mx)) % 180.0

            def apart(a, b):
                d = abs(a - b) % 180.0
                return min(d, 180.0 - d)
            ways = ((apart(way, angle + 90.0), "Distance"), (apart(way, 0.0), "DistanceY"), (apart(way, 90.0), "DistanceX"))
            return min(ways)[1]
        return "Distance"
    if inside_x and inside_y:
        return "Distance"
    return None


def _arc_label_distance(arc, to):
    # Arc parameters are angles in the circle's own coordinate frame.
    center = arc.Location if hasattr(arc, 'Location') else arc.Center
    radial = arc.value((arc.FirstParameter + arc.LastParameter) * 0.5) - center
    return (to - center).dot(radial) / arc.Radius


_label_float = struct.Struct("f")


def _same_label(stored, wanted):
    """Sketcher stores both label coordinates as single-precision floats."""
    if stored == wanted:
        return True
    try:
        return _label_float.pack(stored) == _label_float.pack(wanted)
    except (OverflowError, struct.error):
        return False


def label_for(sketch, c, to_pos, offset=0.0):
    """(LabelDistance, LabelPosition or None) that puts dimension c at to_pos (moveConstraint)."""
    t = c.Type
    to = V(to_pos[0], to_pos[1], 0)
    if t in ("Distance", "DistanceX", "DistanceY", "Radius", "Diameter"):
        p1 = p2 = V(0, 0, 0)
        if c.SecondPos != I.NONE:
            p1 = sketch.getPoint(c.First, c.FirstPos)
            p2 = sketch.getPoint(c.Second, c.SecondPos)
        elif c.Second != UNDEF:
            p1 = sketch.getPoint(c.First, c.FirstPos) if c.FirstPos != I.NONE else V(0, 0, 0)
            g1, g2 = geometry_of(sketch, c.First), geometry_of(sketch, c.Second)
            if is_line(g2):
                if (is_circle(g1) or is_arc(g1)) and c.FirstPos == I.NONE:
                    g1, g2 = g2, g1
                else:
                    a, b = g2.StartPoint, g2.EndPoint
                    d = b - a
                    tt = (p1 - a).dot(d) / d.dot(d) if d.dot(d) > 0 else 0.0
                    p2 = a + d * tt
            if is_circle(g2) or is_arc(g2):
                ct, rad = g2.Center, g2.Radius
                if c.FirstPos != I.NONE:
                    v = p1 - ct
                    if v.Length > 0:
                        v.normalize()
                    p2 = ct + v * rad
                elif is_circle(g1) or is_arc(g1):
                    ct1, r1 = g1.Center, g1.Radius
                    v = ct - ct1
                    between = v.Length
                    if between > 0:
                        v.normalize()
                    if between == 0:
                        # The Sketcher viewer takes both points on the positive
                        # X ray for concentric circles, in constraint order.
                        p1, p2 = ct1 + V(r1, 0, 0), ct + V(rad, 0, 0)
                    elif between >= r1 and between >= rad:
                        p1, p2 = ct1 + v * r1, ct - v * rad
                    elif r1 > rad:
                        p1, p2 = ct1 + v * r1, ct + v * rad
                    else:
                        p1, p2 = ct1 - v * r1, ct - v * rad
                elif is_line(g1):
                    a, b = g1.StartPoint, g1.EndPoint
                    d = b - a
                    tt = (ct - a).dot(d) / d.dot(d) if d.dot(d) > 0 else 0.0
                    p1 = a + d * tt
                    v = p1 - ct
                    if v.Length > 0:
                        v.normalize()
                    p2 = ct + v * rad
        elif c.FirstPos != I.NONE:
            p2 = sketch.getPoint(c.First, c.FirstPos)
        elif c.First != UNDEF:
            g = geometry_of(sketch, c.First)
            if is_line(g):
                p1, p2 = g.StartPoint, g.EndPoint
            elif is_arc(g):
                if t == "Distance":  # arc length
                    return _arc_label_distance(g, to), None
                center = g.Location if hasattr(g, "Location") else g.Center
                p1 = center
                angle = math.atan2(to.y - p1.y, to.x - p1.x)
                r = g.Radius
                if t == "Diameter":
                    p1 = center - V(math.cos(angle), math.sin(angle), 0) * r
                p2 = center + V(math.cos(angle), math.sin(angle), 0) * r
            elif is_circle(g):
                center, r = g.Center, g.Radius
                p1 = center
                v = to - p1
                if v.Length > 0:
                    v.normalize()
                d = v * r
                if t == "Diameter":
                    p1 = center - d
                p2 = center + d
            else:
                return None
        else:
            return None
        vec = to - p2
        if t in ("Distance", "Radius", "Diameter"):
            d = p2 - p1
            if d.Length > 0:
                d.normalize()
        elif t == "DistanceX":
            d = V(1 if p2.x - p1.x >= 1e-7 else -1, 0, 0)
        else:
            d = V(0, 1 if p2.y - p1.y >= 1e-7 else -1, 0)
        if t in ("Radius", "Diameter"):
            distance = vec.x * d.x + vec.y * d.y
            if distance > offset:
                distance -= offset
            return distance, math.atan2(d.y, d.x)
        normal = V(-d.y, d.x, 0)
        distance = vec.x * normal.x + vec.y * normal.y - offset
        vec = to - (p2 + p1) * 0.5
        return distance, vec.x * d.x + vec.y * d.y
    if t == "Angle":
        if c.Second != UNDEF:
            g1, g2 = geometry_of(sketch, c.First), geometry_of(sketch, c.Second)
            if not is_line(g1) or not is_line(g2):
                return None
            a, b = (g1.StartPoint, g1.EndPoint), (g2.StartPoint, g2.EndPoint)
            d1, d2 = a[1] - a[0], b[1] - b[0]
            den = d1.x * d2.y - d1.y * d2.x
            if abs(den) < 1e-12:
                return None
            tt = ((b[0].x - a[0].x) * d2.y - (b[0].y - a[0].y) * d2.x) / den
            p0 = a[0] + d1 * tt
            return 0.5 * (to - p0).Length, None
        g = geometry_of(sketch, c.First)
        if is_line(g):
            p0 = (g.StartPoint + g.EndPoint) * 0.5
            return 0.5 * (to - p0).Length, None
        if is_arc(g):
            return 0.5 * _arc_label_distance(g, to), None
    return None


def _target_bounds(g):
    """Conservative sketch-plane bounds. Leave other curves to exact picking."""
    if isinstance(g, Part.LineSegment):
        a, b = g.StartPoint, g.EndPoint
        return min(a.x, b.x), max(a.x, b.x), min(a.y, b.y), max(a.y, b.y)
    if isinstance(g, (Part.Circle, Part.ArcOfCircle)):
        c, r = g.Center, g.Radius
        return c.x - r, c.x + r, c.y - r, c.y + r
    if isinstance(g, Part.Point):
        return g.X, g.X, g.Y, g.Y
    return None


def model_element_at(snapper, pos, radius):
    """(model geo id, pos) of the part's corner within radius of pos, else its nearest edge
    (modelElementAt, package 11); None when nothing is near."""
    p = V(pos[0], pos[1], 0)
    best_corner = best_edge = radius
    corner = edge = None
    targets = snapper.model_targets()
    # Snapper replaces the list whenever it rebuilds projected geometry.
    # Keep original indices for the external reference added on click.
    bounds = None
    if len(targets) >= 32:
        cached = getattr(snapper, "_dimension_bounds", None)
        if cached is None or cached[0] is not targets or len(cached[1]) != len(targets):
            cached = (targets, [_target_bounds(el.geometry) for _, el in targets])
            snapper._dimension_bounds = cached
        bounds = cached[1]
    x, y = pos[0], pos[1]
    pad = radius + 1e-7
    for i, (_obj, el) in enumerate(targets):
        if bounds is not None and bounds[i] is not None:
            left, right, bottom, top = bounds[i]
            if x < left - pad or x > right + pad or y < bottom - pad or y > top + pad:
                continue
        gid = S.MODEL_BASE - i
        g = el.geometry
        ends = []
        if isinstance(g, Part.Point):
            ends = [((g.X, g.Y), I.START)]
        elif is_line(g):
            ends = [(I.point_of(g, I.START), I.START), (I.point_of(g, I.END), I.END)]
        elif is_arc(g):
            ends = [(I.point_of(g, I.START), I.START), (I.point_of(g, I.END), I.END)]
        for at, at_pos in ends:
            d = math.hypot(at[0] - pos[0], at[1] - pos[1])
            if d < best_corner:
                best_corner, corner = d, (gid, at_pos)
        if isinstance(g, Part.Point):
            continue
        d = M._distance_to(g, p)
        if d < best_edge:
            best_edge, edge = d, (gid, I.NONE)
    return corner or edge


def preselected(sketch):
    """The sketch element under the pointer as a Pick, or None (FreeCAD's preselection)."""
    subs = TB.preselected_subs(sketch)
    sub = subs[0] if subs else ""
    try:
        if sub.startswith("Vertex"):
            geo, pos = sketch.getGeoVertexIndex(int(sub[6:]) - 1)
            return Pick(geo, pos, sub)
        if sub == "RootPoint":
            return Pick(I.ROOT, I.START, sub)
        if sub == "H_Axis":
            return Pick(I.H_AXIS, I.NONE, sub)
        if sub == "V_Axis":
            return Pick(I.V_AXIS, I.NONE, sub)
        if sub.startswith("ExternalEdge"):
            return Pick(-int(sub[12:]) - 2, I.NONE, sub)
        if sub.startswith("Edge"):
            return Pick(int(sub[4:]) - 1, I.NONE, sub)
    except Exception:
        return None
    return None


def same_place(sketch, geo1, pos1, geo2, pos2):
    """True for two points that lie in one place: a distance of 0 between them leaves FreeCAD's
    solver failing on every later change (a driven 0 too), and SolidWorks makes no dimension."""
    if pos1 == I.NONE or pos2 == I.NONE:
        return False
    try:
        return (sketch.getPoint(geo1, pos1) - sketch.getPoint(geo2, pos2)).Length < 1e-7
    except Exception:
        return False


def element_under(sketch, p, radius, skip=(), *, points_only=False, external=False):
    """The sketch point or curve within radius of p (sketch coordinates) as a Pick: what lies
    under a dimension's label that follows the pointer (SolidWorks picks through the label of
    the dimension being made). external: also the sketch's reference curves (ExternalEdgeN)."""
    at = V(p[0], p[1], 0)
    best = None
    try:
        from itertools import count
        # FreeCAD terminates the vertex table with GEO_UNDEF. Large
        # sketches can have more than 10,000 selectable endpoints.
        for v in count():
            geo, pos = sketch.getGeoVertexIndex(v)
            if geo == UNDEF:
                break
            if geo < 0 or geo in skip:
                continue
            d = (sketch.getPoint(geo, pos) - at).Length
            if d <= radius and (best is None or d < best[0]):
                best = (d, Pick(geo, pos, "Vertex%d" % (v + 1)))
    except Exception as _fw_err:
        _fw_log("fwsketch/dimension.py:480", _fw_err)
    if best is not None:
        return best[1]
    if points_only:
        return None
    vertex = None
    curves = list(enumerate(sketch.Geometry))
    if external:
        try:
            # ExternalGeo[0] and [1] are the axes; ExternalGeo[k] is geo -k-1 ("ExternalEdge<k-1>")
            curves += [(-k - 1, g) for k, g in enumerate(sketch.ExternalGeo) if k >= 2]
        except Exception as _fw_err:
            _fw_log("fwsketch/dimension.py:external-under", _fw_err)
    for i, g in curves:
        if i in skip or isinstance(g, Part.Point):
            continue
        try:
            # Avoid constructing a pair of OCC shapes for every simple
            # sketch edge. Keep arc limits and spline extrema with OCC.
            if isinstance(g, Part.LineSegment):
                start = g.StartPoint
                span = g.EndPoint - start
                squared = span.dot(span)
                if not squared:
                    continue
                offset = at - start
                t = max(0.0, min(1.0, offset.dot(span) / squared))
                d = (offset - span * t).Length
            elif isinstance(g, Part.Circle):
                offset = at - g.Center
                normal = g.Axis
                height = offset.dot(normal)
                d = math.hypot((offset - normal * height).Length - g.Radius, height)
            else:
                if isinstance(g, Part.ArcOfCircle):
                    # Every point of the trimmed arc is exactly R from its
                    # centre. Only reject definite misses. Keep the native
                    # distance for the ends, sweep and near-boundary cases.
                    try:
                        center = g.Location if hasattr(g, "Location") else g.Center
                        r = g.Radius
                        gap = abs((at - center).Length - r)
                        guard = max(1e-6, 1e-12 * max(center.Length, r))
                        if gap > radius + guard:
                            continue
                    except Exception:
                        pass  # Let the kernel decide if the estimate failed.
                if vertex is None:
                    vertex = Part.Vertex(at)
                d = g.toShape().distToShape(vertex)[0]
        except Exception:
            continue
        if d <= radius and (best is None or d < best[0]):
            name = "Edge%d" % (i + 1) if i >= 0 else "ExternalEdge%d" % (-i - 2)
            best = (d, Pick(i, I.NONE, name))
    return best[1] if best is not None else None


# SoDatumLabel.datumtype values (Gui/SoDatumLabel.h)
_ANGLE, _DISTANCE, _DISTANCEX, _DISTANCEY, _RADIUS, _DIAMETER, _SYMMETRIC, _ARCLENGTH = range(8)


def _label_node(index):
    """FreeCAD's SoDatumLabel drawing constraint index in the sketch being edited, or None."""
    try:
        from .. import dimdisplay
        _parent, group = dimdisplay._parent_and_group(Gui.ActiveDocument.ActiveView)
        if group is None or not 0 <= index < group.getNumChildren():
            return None
        sep = group.getChild(index)
        if sep.getNumChildren() < 1:
            return None
        node = sep.getChild(0)
        if node.getTypeId().getName().getString() != "SoDatumLabel":
            return None
        return node
    except Exception as _fw_err:
        _fw_log("fwsketch/dimension.py:label-node", _fw_err)
        return None


def label_text_box(node, px):
    """(centre x, y, half width, half height, angle) of a SoDatumLabel's value text in sketch
    units, as SoDatumLabel::getLabelTextCenter places it; the text size is estimated from the
    font size and the string (the drawn image size is not readable from Python). None when the
    label has no text place (symmetric, too few points)."""
    n = node.pnts.getNum()
    if n < 2:
        return None
    p1, p2 = node.pnts[0], node.pnts[1]
    x1, y1, x2, y2 = p1[0], p1[1], p2[0], p2[1]
    kind = node.datumtype.getValue()
    a = node.param1.getValue()
    angle = 0.0
    try:
        size = float(node.size.getValue())
    except Exception:
        size = 12.0
    try:
        parts = [node.string[k] for k in range(node.string.getNum())]
        text = "".join(x.getString() if hasattr(x, "getString") else str(x) for x in parts)
    except Exception:
        text = ""
    half_h = 0.5 * 1.3 * size * px
    half_w = 0.5 * max(len(text), 3) * 0.62 * size * px
    if kind in (_DISTANCE, _DISTANCEX, _DISTANCEY):
        if kind == _DISTANCE:
            dx, dy = x2 - x1, y2 - y1
        elif kind == _DISTANCEX:
            dx, dy = (1.0 if x2 - x1 >= 1e-7 else -1.0), 0.0
        else:
            dx, dy = 0.0, (1.0 if y2 - y1 >= 1e-7 else -1.0)
        length = math.hypot(dx, dy)
        if length < 1e-12:
            return None
        dx, dy = dx / length, dy / length
        nx, ny = -dy, dx
        proj = (x2 - x1) * nx + (y2 - y1) * ny
        mx, my = 0.5 * (x1 + proj * nx + x2), 0.5 * (y1 + proj * ny + y2)
        b = node.param2.getValue()
        cx, cy = mx + nx * a + dx * b, my + ny * a + dy * b
        angle = math.atan2(dy, dx)
    elif kind in (_RADIUS, _DIAMETER):
        dx, dy = x2 - x1, y2 - y1
        length = math.hypot(dx, dy)
        if length < 1e-12:
            return None
        dx, dy = dx / length, dy / length
        cx, cy = x2 + a * dx, y2 + a * dy
        angle = math.atan2(dy, dx)
    elif kind == _ANGLE:
        mid = node.param2.getValue() + 0.5 * node.param3.getValue()
        cx, cy = x1 + 2.0 * a * math.cos(mid), y1 + 2.0 * a * math.sin(mid)
    elif kind == _ARCLENGTH and n >= 3:
        p3 = node.pnts[2]
        vx, vy = 0.5 * (x2 + p3[0]) - x1, 0.5 * (y2 + p3[1]) - y1
        length = math.hypot(vx, vy)
        if length < 1e-12:
            return None
        cx, cy = x1 + vx / length * (a + 2 * half_h), y1 + vy / length * (a + 2 * half_h)
    else:
        return None
    return cx, cy, half_w, half_h, angle


def on_label_text(index, p, px):
    """True when p (sketch coordinates) is on the value text of dimension index (with a few
    pixels to spare), False when it is on the label's lines only; None when unknown."""
    node = _label_node(index)
    if node is None or p is None or not px:
        return None
    try:
        box = label_text_box(node, px)
    except Exception as _fw_err:
        _fw_log("fwsketch/dimension.py:label-text", _fw_err)
        return None
    if box is None:
        return None
    cx, cy, half_w, half_h, angle = box
    c, s = math.cos(angle), math.sin(angle)
    ox, oy = p[0] - cx, p[1] - cy
    along, across = ox * c + oy * s, -ox * s + oy * c
    spare = 3.0 * px
    return abs(along) <= half_w + spare and abs(across) <= half_h + spare


def referenced_geos(c):
    """The geometry ids a constraint uses."""
    return {g for g in (c.First, c.Second, c.Third) if g != UNDEF}


def outline(g):
    if is_line(g):
        return [(g.StartPoint.x, g.StartPoint.y), (g.EndPoint.x, g.EndPoint.y)]
    if is_arc(g):
        return geom.sketch_arc_points(g)
    if is_circle(g):
        return geom.circle_points((g.Center.x, g.Center.y), g.Radius)
    return []


# --- the tool -------------------------------------------------------------------------------------
def _close_tool_page():
    """The page of the tool Smart Dimension replaced (Polygon, Rectangle...) goes, as in SolidWorks:
    Smart Dimension shows its Dimension PropertyManager once a dimension is placed or picked."""
    try:
        from .. import nativepms, sketchtoolpm
        page = sketchtoolpm.current()
        if isinstance(page, nativepms._ToolOptionsPage):
            page.taken_over()
        elif page is not None:
            from .. import holeposition
            if isinstance(page, holeposition.HolePositionPage):
                page.yield_to_tool()
    except Exception as error:
        App.Console.PrintLog("FreeCAD Smart Dimension: old tool page: %s\n" % error)


def _close_dimension_page():
    """SolidWorks: Esc that ends Smart Dimension also closes the Dimension PM of the dimension just
    placed (keeping it), so no OK is needed (PC workflow pass 11-12, step 2)."""
    try:
        from .. import sketchtoolpm, dimensionpm
        page = sketchtoolpm.current()
        if isinstance(page, dimensionpm.DimensionPage):
            page.accept()
    except Exception as _fw_err:
        _fw_log("fwsketch/dimension.py:527", _fw_err)


class DimensionTool(SketchTool):
    """Smart Dimension. Picks with left clicks, M for the other kinds, a click on empty space or
    after two picks places the dimension, Esc drops an unplaced one (then ends the tool)."""

    def __init__(self, gdoc, sketch, initial=()):
        super().__init__(gdoc, sketch)
        self.doc = sketch.Document
        self.picks = {k: [] for k in KINDS}
        self.mode = FIRST
        self.special = NO_SPECIAL
        self._side_diameter = None
        self._text_side = None
        self.indexes = []            # constraints being placed
        self.over_defining = []      # of those, the ones made driven because they would over-define
        self.last_pos = (0.0, 0.0)
        self.pixel = 0.0
        self.hover = None            # the model hit or projected snap under the pointer
        self.model_highlight = None
        self.hover_pending = False
        self.open = False            # a transaction of ours is open
        self._transaction_id = None
        self._finalizing = False
        self._pm_placement = None
        self.initial = list(initial)
        self.placed = []             # (type, value, driving) per placed dimension, for tests
        self.events = []             # for tests
        self.forced = None           # fix285: "DistanceX" / "DistanceY": Horizontal / Vertical Dimension
        self.orient_lock = None      # right-click lock: the picks it was made for (None: not locked)
        self._lock_shown = ""        # the padlock sign on the pointer now (lock_sign())
        self._lock_cursors = {}

    def icon_name(self):
        return "Sketcher_Crosshair"

    def icon_badge(self):
        return "Constraint_Dimension"

    def title(self):
        return {"DistanceX": "Horizontal Dimension", "DistanceY": "Vertical Dimension"}.get(self.forced, "Smart Dimension")

    def is_first_state(self):
        return self.empty()

    # --- life ----------------------------------------------------------------------------------
    def begin(self):
        super().begin()
        _close_tool_page()
        self.open_command("Dimension")
        if self.initial:
            # fix294: a line picked before Smart Dimension: the dimension is made once the command has
            # returned. Made inside it, FreeCAD committed it as "Add length constraint" with the command,
            # so Esc could not drop it; SolidWorks' dimension follows the pointer until the click
            QtCore.QTimer.singleShot(0, self._initial_later)
        else:
            self.handle_initial_selection()

    def _initial_later(self):
        if TB.active() is not self:
            return
        if self._another_edit():
            return
        self.ensure_open()
        self.handle_initial_selection()
        try:
            if self.indexes and self.last_pos is not None:
                self.move_constraints(self.last_pos)
        except Exception as _fw_err:
            _fw_log("fwsketch/dimension.py:initial-later", _fw_err)

    def end(self):
        self.clear_hover()
        if self.model_highlight is not None:
            self.model_highlight.remove()
            self.model_highlight = None
        try:
            if self.open:
                # slotResetEdit queues end(). Another tool can already own
                # the active transaction, even in the very same document.
                if self._transaction_id is not None and self._transaction_id == self._current_id():
                    self.abort()
                else:
                    self.open = False
                    return
        finally:
            super().end()       # crash hunt 12-10: always, so a closed document never leaves this tool "running"
        try:
            self.sketch.solve()
        except Exception as _fw_err:
            _fw_log("fwsketch/dimension.py:577", _fw_err)

    def reset(self):
        # SketchTool.reset is called from begin(); the dimension tool keeps its own state in reset_tool
        self.suggestions = []
        if self.scene is not None:
            self.scene.clear()

    def cancel_current(self):
        self.reset_tool()

    # --- transactions ----------------------------------------------------------------------------
    def _current_id(self):
        try:
            # App.getActiveTransaction only reports the foreground document.
            # The document ID also covers a booked, still-empty preview.
            if hasattr(self.doc, "getBookedTransactionID"):
                return self.doc.getBookedTransactionID() or None
            active = App.getActiveTransaction()
            return active[1] if active else None
        except Exception as error:
            _fw_log("dimension.py:transaction id", error)
            return None

    def _another_edit(self):
        if not placepick.in_front(self.doc):
            return True
        active = self._current_id()
        return active is not None and (not self.open or active != self._transaction_id)

    def open_command(self, name, solve=True):
        if self.open:
            self.abort(solve)
        # A new preview can have identical picks after an unpick or
        # a mode change. A right-click applies only to the old preview.
        self.orient_lock = None
        self.doc.openTransaction(name)
        try:
            self._transaction_id = self._current_id()
            self.open = True
        except BaseException:
            try:
                self.doc.abortTransaction()
            except Exception:
                pass
            raise

    def ensure_open(self, name="Dimension"):
        """Reopen the preview transaction if FreeCAD closed it explicitly."""
        if self.open:
            try:
                active = App.getActiveTransaction()
            except Exception:
                active = None
            if active is None:
                self.open = False
        if not self.open:
            self.open_command(name)

    def abort(self, solve=True):
        self.orient_lock = None
        owner = self._transaction_id
        if not self.open or owner is None or self._current_id() != owner:
            self.open = False
            return
        # abortCommand: close FreeCAD's active transaction too, even when nothing was changed yet,
        # otherwise the next change anywhere (a recompute) opens a "Dimension" undo step on its own
        changed = True
        if self.open:
            self.open = False
            try:
                changed = self.doc.HasPendingTransaction        # not for one that is only announced
                self.doc.abortTransaction()
            except Exception as _fw_err:        # the document closed under the tool (crash hunt 12-10)
                _fw_log("fwsketch/dimension.py:abort", _fw_err)
        try:
            if placepick.in_front(self.doc) and self._current_id() == owner:
                App.closeActiveTransaction(True, owner)
        except Exception as _fw_err:
            _fw_log("fwsketch/dimension.py:620", _fw_err)
        if not changed:
            overdefined.solved()
            return
        if not solve:
            return
        try:
            self.sketch.solve()
            overdefined.solved()
        except Exception as _fw_err:
            _fw_log("fwsketch/dimension.py:624", _fw_err)

    def commit(self):
        self.orient_lock = None
        owner = self._transaction_id
        if not self.open or owner is None or self._current_id() != owner:
            self.open = False
            return
        self.doc.commitTransaction()
        self.open = False
        try:
            if placepick.in_front(self.doc) and self._current_id() == owner:
                App.closeActiveTransaction(False, owner)
        except Exception as _fw_err:
            _fw_log("fwsketch/dimension.py:633", _fw_err)

    def restart(self, name):
        """restartCommand: drop what was made for the picks so far, keep the picks."""
        self.special = NO_SPECIAL
        self.angle_lines = None
        self.unselect_model_picks()
        self.open_command(name, solve=False)        # the next dimension is solved at once, or overdefined's watcher does it
        self.restore_model_picks()
        self._side_diameter = None
        self._text_side = None
        self.indexes = []
        self.over_defining = []

    def reset_tool(self):
        if self._another_edit():
            return
        self.diam_watch = None
        self.clear_hover()
        self.abort()
        try:
            Gui.Selection.clearSelection()
        except Exception as _fw_err:
            _fw_log("fwsketch/dimension.py:652", _fw_err)
        self.open_command("Dimension")
        self._side_diameter = None
        self._text_side = None
        self.indexes = []
        self.over_defining = []
        self.special = NO_SPECIAL
        self.mode = FIRST
        self.orient_lock = None
        for k in KINDS:
            self.picks[k] = []
        if self.scene is not None:
            self.scene.clear()

    def aborted(self):
        """hasBeenAborted: the user undid under the tool (Ctrl+Z)."""
        return bool(self.indexes) and self.indexes[-1] != self.sketch.ConstraintCount - 1

    # --- events ----------------------------------------------------------------------------------
    def _filter(self, obj, event):
        if self._finalizing or MB.editor_open():
            return False
        from . import dimdrag
        answer = dimdrag.filter(self, obj, event)   # package 36: dimension drags, drag to nothing
        if answer is not None:
            return answer
        t = event.type()
        if obj is self.viewport and t == QtCore.QEvent.Leave:
            self.clear_hover()
        if (obj is self.viewport or obj is self.quarter) and t == QtCore.QEvent.MouseMove:
            if self._other_down or TB.other_buttons(event):
                return False
            self._move(self._global(event))
            return False  # FreeCAD still preselects what is under the pointer: the picks use it
        return super()._filter(obj, event)

    def _left_press(self, event):
        self._press = (self._global(event), False)

    def _left_release(self):
        if self._press is None:
            return
        self._press = None
        at = getattr(self, "_release_at", None)
        pixel = self.event_pixel(at) if at is not None else self.view.getCursorPos()
        p = self.plane_point(*pixel)
        if p is None:
            return
        self.pixel = self.pixel_size(*pixel)
        self.release(p, model_pos=pixel)

    def _key(self, key):
        if key == QtCore.Qt.Key_Escape:
            self.events.append(("escape", list(self.indexes), len(self.sketch.ExternalGeo)))
            self.quit()
            self.events.append(("after-escape", len(self.sketch.ExternalGeo), list(self.doc.UndoNames[:2])))
            return True
        if key == QtCore.Qt.Key_M:
            self.cycle_mode()
            return True
        return False

    def quit(self):
        if self.indexes:
            self.reset_tool()   # the dimension being made goes, the tool stays
        else:
            self.end()
            _close_dimension_page()

    def cycle_mode(self):
        if self._another_edit():
            return
        self.mode = {FIRST: SECOND, SECOND: THIRD, THIRD: FOURTH, FOURTH: FIFTH}.get(self.mode, FIRST)
        self.make_constraint(self.last_pos)

    def _move(self, at=None):
        if TB.active() is not self or self.scene is None or self._another_edit():
            return
        if at is None:
            p, px = self.pointer()
        else:
            pixel = self.event_pixel(at)
            p, px = self.plane_point(*pixel), self.pixel_size(*pixel)
        if p is None:
            return
        self.last_pos, self.pixel = p, px
        if self.aborted():
            self.reset_tool()
            return
        if not self.hover_pending:
            self.hover_pending = True
            QtCore.QTimer.singleShot(0, self.show_model_hover)
        if self.special == LINE_OR_POINTS_DISTANCE and not self.orientation_locked():
            self.update_distance_type(p)
        if getattr(self, "angle_lines", None) and self.indexes and not self.orientation_locked():
            self.update_angle_quadrant(p)
        if getattr(self, "diam_watch", None) and self.indexes and self.mode == FIRST:
            # the pointer crossed the centerline: distance <-> diameter (SolidWorks)
            now = any(self.across_centerline(c_, g_, q_, p) for c_, g_, q_ in self.diam_watch)
            if now != getattr(self, "diam_now", False):
                self.make_constraint(p)
        self.move_constraints(p)
        self.show_lock_sign()
        return True

    # --- right-click lock --------------------------------------------------------------------------
    def _pick_key(self):
        return tuple((k, q.name, q.geo, q.pos) for k in KINDS for q in self.picks[k])

    def orientation_locked(self):
        """The lock holds only for the dimension it was made on: new picks or a placed dimension end it."""
        return self.orient_lock is not None and bool(self.indexes) and self.orient_lock == self._pick_key()

    def lockable_kind(self):
        """The type of the dimension being placed when a right-click locks or unlocks it, else None."""
        if not right_click_lock_on() or not self.indexes:
            return None
        try:
            kind = self.sketch.Constraints[self.indexes[-1]].Type
        except Exception:
            return None
        if kind == "Angle":
            return kind if getattr(self, "angle_lines", None) else None
        if kind in ("Distance", "DistanceX", "DistanceY") and self.special == LINE_OR_POINTS_DISTANCE:
            return kind
        return None

    def lock_orientation(self):
        """Right-click while a linear or angle dimension is being placed (option on): lock its
        orientation or quadrant, or unlock it again. True when the click was used for that;
        otherwise the usual right-click runs."""
        kind = self.lockable_kind()
        if kind is None:
            return False
        if self.orientation_locked():
            self.orient_lock = None
            self.events.append(("orient-unlock", kind))
            self._move()                # the free dimension follows the pointer again at once
        else:
            self.orient_lock = self._pick_key()
            self.events.append(("orient-lock", kind))
        self.show_lock_sign()
        return True

    def lock_sign(self):
        """"" (a right-click does not lock here), "open" (it locks) or "closed" (it unlocks)."""
        if self.lockable_kind() is None:
            return ""
        return "closed" if self.orientation_locked() else "open"

    def show_lock_sign(self):
        """SOLIDWORKS' mouse with a padlock beside the pointer while a right-click locks or unlocks."""
        if self.cursor is None or self.viewport is None:
            return
        sign = self.lock_sign()
        if sign == self._lock_shown:
            return
        try:
            if sign not in self._lock_cursors:
                badge = self.icon_badge() + {"": "", "open": "_Lock", "closed": "_Locked"}[sign]
                self._lock_cursors[sign] = ToolCursor(self.icon_name(), self.ratio, badge)
            self.cursor = self._lock_cursors[sign]
            self.viewport.setCursor(self.cursor.cursor())
            self._lock_shown = sign
        except RuntimeError as _fw_err:
            _fw_log("fwsketch/dimension.py:show_lock_sign", _fw_err)

    def _context_click(self):
        if self.lock_orientation():
            self._press = None
            return
        super()._context_click()

    # --- picking -----------------------------------------------------------------------------------
    def pick_count(self):
        return sum(len(v) for v in self.picks.values())

    def hint_state(self):
        return min(self.pick_count(), 2) if not self.indexes else 2

    def empty(self):
        return all(not self.picks[k] for k in (POINT, LINE, CIRCLE, ELLIPSE))

    def selected_yet(self, pick):
        return any(pick.same(q) for k in (POINT, LINE, CIRCLE, ELLIPSE) for q in self.picks[k])

    def snap_radius(self):
        return max(1, App.ParamGet(SNAP_GROUP).GetInt("SnapRadius", 5)) * self.pixel

    def _model_edge(self, model_pos):
        if model_pos is None or not modelpick.wanted():
            return None
        return modelpick.element_under(self.view, self.sketch, model_pos, edges_only=True)

    def _edge_over_axis(self, model_pos):
        """FreeCAD has the sketch's axis under the pointer, which is not drawn, and the part has an edge there."""
        return modelpick.hidden_axis_preselected(self.sketch) and self._model_edge(model_pos) is not None

    def _model_candidate(self, p, model_pos):
        hit = self._model_edge(model_pos)
        if hit is not None:
            obj, sub = hit
            pos = I.START if sub.startswith("Vertex") else I.NONE
            return obj, M.ModelElement(sub, None), pos
        if self.pixel > 0.0:
            found = model_element_at(self.snapper, p, self.snap_radius())
            if found is not None:
                geo, pos = found
                obj, element = self.snapper.model_targets()[S.MODEL_BASE - geo]
                return obj, element, pos
        return None

    def _resolve_model(self, target):
        resolved = self.snapper.resolve_model_target(*target)
        if resolved is None:
            return None
        geo, pos = resolved
        geometry = geometry_of(self.sketch, geo)
        if geometry is None:
            return None
        if isinstance(geometry, Part.Point):
            pos = I.START
        if kind_of(self.sketch, geo, pos) is None:
            return None
        return geo, pos

    def pick_model(self, p, model_pos=None):
        """The part's corner or edge under the pointer as a pick through a reference; (pick, the
        reference is new)."""
        found = self._model_candidate(p, model_pos)
        if found is None:
            return None, False
        before = self.sketch.ExternalGeometry, len(self.doc.Objects)
        resolved = self._resolve_model(found)
        new_reference = before != (self.sketch.ExternalGeometry, len(self.doc.Objects))
        if resolved is None:
            return None, new_reference
        geo, pos = resolved
        return Pick(geo, pos, self.reference_name(geo, pos), found), new_reference

    def reference_name(self, geo, pos):
        if pos == I.NONE:
            return "ExternalEdge%d" % (-geo - 2)
        for i in range(3 * self.sketch.GeometryCount + 4 * len(self.sketch.ExternalGeo)):
            try:
                g, p = self.sketch.getGeoVertexIndex(i)
            except Exception:
                break
            if g == UNDEF:
                break
            if (g, p) == (geo, pos):
                return "Vertex%d" % (i + 1)
        return ""

    def unselect_model_picks(self):
        for k in KINDS:
            for pick in self.picks[k]:
                if pick.model is not None and pick.name:
                    try:
                        Gui.Selection.removeSelection(self.sketch, pick.name)
                    except Exception as _fw_err:
                        _fw_log("fwsketch/dimension.py:790", _fw_err)

    def restore_model_picks(self):
        """After an abort the references are gone: make them again, the picks follow their new ids."""
        self.snapper.sketch_changed()
        for k in KINDS:
            kept = []
            for pick in self.picks[k]:
                if pick.model is not None:
                    resolved = self._resolve_model(pick.model)
                    if resolved is None:
                        continue
                    pick.geo, pick.pos = resolved
                    pick.name = self.reference_name(pick.geo, pick.pos)
                    if pick.name:
                        try:
                            Gui.Selection.addSelection(self.doc.Name, self.sketch.Name, pick.name)
                        except Exception as _fw_err:
                            _fw_log("fwsketch/dimension.py:808", _fw_err)
                kept.append(pick)
            self.picks[k] = kept

    def release(self, p, forced_pick=None, *, model_pos=None):
        """releaseButton: a pick, an unpick, the placing click, or a click on nothing.
        forced_pick (dragdim-1127): the element pressed at the start of a click-drag, picked as if clicked."""
        if self._another_edit():
            return
        self.ensure_open()
        if forced_pick is None and self.pick_count() >= 2 and self.indexes and \
                not self.arc_other_end(preselected(self.sketch)) and not self.arc_three_points(preselected(self.sketch)):
            self.clear_hover()
            self._place_release(p, model_pos)
            return
        self.mode = FIRST
        pick = forced_pick if forced_pick is not None else preselected(self.sketch)
        new_reference = False
        if pick is not None and forced_pick is None and self._edge_over_axis(model_pos):
            pick = None
        if pick is None:
            pick = self._under_label(p, self.pixel or 0.0)
        if pick is None:
            pick, new_reference = self.pick_model(p, model_pos)
        self.clear_hover()
        if pick is None:
            if new_reference:
                self.restart("Dimension")
                if not self.empty():
                    self.make_constraint(p)
                return
            try:
                self.events.append(("miss", list(Gui.Selection.getPreselection().SubElementNames)))
            except Exception:
                self.events.append(("miss", None))
            self._place_release(p, model_pos)
            return
        kind = kind_of(self.sketch, pick.geo, pick.pos)
        if kind is None:
            self.events.append(("nokind", pick.name))
            return
        self.events.append(("pick", pick.name, kind, list(self.doc.UndoNames[:3])))
        try:
            pick.shift = bool(QtWidgets.QApplication.keyboardModifiers() & QtCore.Qt.ShiftModifier)
        except Exception:
            pick.shift = False
        pick.at = (p[0], p[1])
        if not self.selected_yet(pick):
            self.picks[kind].append(pick)
            if self.make_constraint(p):
                if self.forced and self.indexes:
                    self.update_distance_type(p)        # fix285: only the horizontal / vertical distance
                if pick.name:
                    try:
                        Gui.Selection.addSelection(self.doc.Name, self.sketch.Name, pick.name)
                    except Exception as _fw_err:
                        _fw_log("fwsketch/dimension.py:866", _fw_err)
            else:
                self.picks[kind].pop()
                if pick.model is not None and new_reference:
                    self.restart("Dimension")  # takes the unused reference out again
                    if not self.empty():
                        self.make_constraint(p)
        else:
            for k in KINDS:
                self.picks[k] = [q for q in self.picks[k] if not q.same(pick)]
            if not self.empty():
                self.make_constraint(p)
            else:
                self.restart("Dimension")
            try:
                Gui.Selection.removeSelection(self.sketch, pick.name)
            except Exception as _fw_err:
                _fw_log("fwsketch/dimension.py:883", _fw_err)

    def arc_other_end(self, pick):
        """An arc and one of its ends are picked and the pointer is on its other end: SolidWorks
        takes that third pick and dimensions the arc's length."""
        pts, cir = self.picks[POINT], self.picks[CIRCLE]
        if pick is None or len(pts) != 1 or len(cir) != 1 or self.pick_count() != 2:
            return False
        c, q = cir[0], pts[0]
        if q.geo != c.geo or not is_arc(geometry_of(self.sketch, c.geo)):
            return False
        return (pick.geo, {I.START: I.END, I.END: I.START}.get(q.pos)) == (c.geo, pick.pos)

    def _arc_of_points(self, picks):
        """The arc whose centre, start and end are exactly these three point picks, or None."""
        if len(picks) != 3 or len({q.geo for q in picks}) != 1:
            return None
        geo = picks[0].geo
        if geo < 0 or {q.pos for q in picks} != {I.START, I.END, I.MID} or not is_arc(geometry_of(self.sketch, geo)):
            return None
        return geo

    def arc_three_points(self, pick):
        """Two of an arc's centre and ends are picked and the pointer is on the third: SolidWorks
        takes it as a third pick and dimensions the arc's angle (dimension review 2, owner call 1)."""
        pts = self.picks[POINT]
        if pick is None or len(pts) != 2 or self.pick_count() != 2:
            return False
        return self._arc_of_points(pts + [pick]) is not None

    def handle_initial_selection(self):
        if not self.initial:
            return
        self.events.append(("initial", list(self.initial)))
        if len(self.initial) > 2:
            # SolidWorks' Smart Dimension takes at most two picked entities; more (a whole rectangle
            # picked) starts it empty, never FreeCAD's Equal chain over the picked lines
            self.initial = []
            Gui.Selection.clearSelection()
            return
        self.mode = FIRST
        for name in self.initial:
            pick = None
            try:
                if name.startswith("Vertex"):
                    geo, pos = self.sketch.getGeoVertexIndex(int(name[6:]) - 1)
                    pick = Pick(geo, pos, name)
                elif name.startswith("ExternalEdge"):
                    pick = Pick(-int(name[12:]) - 2, I.NONE, name)
                elif name.startswith("Edge"):
                    pick = Pick(int(name[4:]) - 1, I.NONE, name)
                elif name == "RootPoint":
                    pick = Pick(I.ROOT, I.START, name)
                elif name == "H_Axis":
                    pick = Pick(I.H_AXIS, I.NONE, name)
                elif name == "V_Axis":
                    pick = Pick(I.V_AXIS, I.NONE, name)
            except Exception:
                pick = None
            if pick is None:
                continue
            kind = kind_of(self.sketch, pick.geo, pick.pos)
            if kind is not None:
                self.picks[kind].append(pick)
        if not self.make_constraint((0.0, 0.0)):
            for k in KINDS:
                self.picks[k] = []

    # --- the part under the pointer (11) ---------------------------------------------------------------
    def _waiting_for_target(self):
        # One point now has no preview constraint. It still owns the
        # next pick, so the native drag of an old label is inactive.
        return (not self.indexes and not self.forced
                and self.pick_count() == 1 and bool(self.picks[POINT]))

    def _under_label(self, p, px):
        """The same obscured target must light up and receive the click."""
        subs = TB.preselected_subs(self.sketch)
        if p is None or not subs or not subs[0].startswith("Constraint"):
            return None
        if self.indexes or self._waiting_for_target():
            return element_under(self.sketch, p, max(px * 8.0, 1e-6), external=True)
        relation = _relation_glyph(self.sketch, subs[0])
        pick = element_under(self.sketch, p, max(px * 6.0, 1e-6), points_only=not relation)
        if pick is None and not relation:
            pick = self.curve_past_label(subs[0], p, px)
        return pick

    def _label_index(self, sub):
        try:
            index = int(sub[len("Constraint"):]) - 1
            c = self.sketch.Constraints[index]
        except Exception:
            return None, None
        return index, c

    def curve_past_label(self, sub, p, px):
        """A curve (sketch or reference) under a placed dimension's extension or dimension line
        that the dimension does not use: Smart Dimension picks it. In FreeCAD 1.1 those lines
        take the preselection, so a part's wall under the extension line of a circle's diameter
        could not be picked (the click opened the diameter's Modify box). The value text still
        belongs to the dimension, and so does the dimension's own geometry."""
        index, c = self._label_index(sub)
        if c is None or c.Type not in DIMENSIONAL or p is None or not px:
            return None
        if on_label_text(index, p, px) is not False:
            return None
        return element_under(self.sketch, p, max(px * 6.0, 1e-6), skip=referenced_geos(c), external=True)

    def label_yields(self, sub, p, px, model_pos):
        """True when a press on placed dimension sub (its lines, not its text) is over a curve or
        a part edge that Smart Dimension should pick instead (what show_model_hover lights)."""
        if self.curve_past_label(sub, p, px) is not None:
            return True
        index, c = self._label_index(sub)
        if c is None or c.Type not in DIMENSIONAL or on_label_text(index, p, px) is not False:
            return False
        try:
            self.pixel = px
            return self._model_candidate(p, model_pos) is not None
        except Exception as _fw_err:
            _fw_log("fwsketch/dimension.py:label-yields", _fw_err)
            return False

    def _label_text_preselected(self, p, px):
        subs = TB.preselected_subs(self.sketch)
        if p is None or not subs or not subs[0].startswith("Constraint"):
            return False
        index, c = self._label_index(subs[0])
        if c is None or c.Type not in DIMENSIONAL:
            return False
        return on_label_text(index, p, px) is not False

    def show_model_hover(self):
        if not self.hover_pending or TB.active() is not self or self.scene is None:
            return
        self.hover_pending = False
        if self._another_edit() or not self._still_editing():
            return
        pixel = self.view.getCursorPos()
        p, px = self.plane_point(*pixel), self.pixel_size(*pixel)
        on_sketch = preselected(self.sketch) is not None and not self._edge_over_axis(pixel)
        if not on_sketch:
            try:
                pick = self._under_label(p, px)
                if pick is not None:
                    key = ("sketch", pick.geo, pick.pos)
                    if key == self.hover:
                        return
                    self.clear_hover()
                    self.hover = key
                    if pick.pos != I.NONE:
                        point = self.sketch.getPoint(pick.geo, pick.pos)
                        self.scene.points("hover", [(point.x, point.y)])
                    else:
                        geom = geometry_of(self.sketch, pick.geo)
                        path = outline(geom)
                        if not path and geom is not None:
                            path = [(q.x, q.y) for q in geom.toShape().discretize(Number=48)]
                        if path:
                            self.scene.lines("hover", [path])
                    return
            except Exception as error:
                _fw_log("dimension.py:occluded-hover", error)
                self.clear_hover()
        if not on_sketch and not self.indexes and not self._waiting_for_target() \
                and self._label_text_preselected(p, px):
            # the click goes to that dimension's text (its Modify box): light no part edge under it
            self.clear_hover()
            return
        hit = self._model_edge(pixel) if not on_sketch else None
        found = hit
        if found is None and not on_sketch and p is not None and px > 0.0 and self.snapper.p.model:
            found = model_element_at(self.snapper, p, max(1, App.ParamGet(SNAP_GROUP).GetInt("SnapRadius", 5)) * px)
        if found == self.hover:
            return
        self.clear_hover()
        self.hover = found
        if hit is not None:
            if self.model_highlight is None:
                self.model_highlight = modelpick.Highlight(self.view)
            self.model_highlight.show(*modelpick.element_points(*hit))
            return
        if found is None:
            return
        g = self.snapper.geometry(found[0])
        if found[1] != I.NONE:
            at = (g.X, g.Y) if isinstance(g, Part.Point) else I.point_of(g, found[1])
            self.scene.points("hover", [at])
            self.scene.lines("hover", [])
        else:
            self.scene.points("hover", [])
            self.scene.lines("hover", [outline(g)])

    def clear_hover(self):
        self.hover = None
        self.hover_pending = False
        if self.model_highlight is not None:
            self.model_highlight.clear()
        if self.scene is not None:
            self.scene.points("hover", [])
            self.scene.lines("hover", [])

    # --- what the picks make -------------------------------------------------------------------------
    def make_constraint(self, p):
        """makeAppropriateConstraint: the dimension or relation for the picks in the current mode;
        False when the last pick is not allowed with the others."""
        pts, lns, cir, ell = (self.picks[POINT], self.picks[LINE], self.picks[CIRCLE], self.picks[ELLIPSE])
        n_p, n_l, n_c, n_e, n_s = len(pts), len(lns), len(cir), len(ell), len(self.picks[SPLINE])
        allowed = False
        if n_p:
            if (n_l, n_c, n_e, n_s) == (0, 0, 0, 0):
                if n_p == 1:
                    allowed = self.cts_1point(p)
                elif n_p == 2:
                    allowed = self.cts_2point(p)
                elif n_p == 3:
                    allowed = self.cts_3point()
                else:
                    allowed = self.cts_4point()
            elif (n_l, n_c, n_e, n_s) == (1, 0, 0, 0):
                if n_p == 1:
                    allowed = self.cts_1point_1line(p)
                elif n_p == 2:
                    allowed = self.cts_2point_1line(p)
                else:
                    allowed = self.cts_3point_1line(p)
            elif (n_p, n_l, n_c, n_e, n_s) == (1, 0, 1, 0, 0):
                allowed = self.cts_1point_1circle(p)
            elif (n_p, n_l, n_c, n_e, n_s) == (2, 0, 1, 0, 0):
                allowed = self.cts_2point_1circle(p)
        elif n_l:
            if (n_c, n_e, n_s) == (0, 0, 0):
                if n_l == 1:
                    allowed = self.cts_1line(p)
                elif n_l == 2:
                    allowed = self.cts_2line(p)
                else:
                    allowed = self.cts_3line()
            elif (n_l, n_c, n_e, n_s) == (1, 1, 0, 0):
                allowed = self.cts_1line_1circle(p)
            elif (n_l, n_c, n_e, n_s) == (1, 2, 0, 0):
                allowed = self.cts_1line_2circle()
        elif n_c:
            if (n_e, n_s) == (0, 0):
                if n_c == 1:
                    allowed = self.cts_1circle(p)
                elif n_c == 2:
                    allowed = self.cts_2circle(p)
                else:
                    allowed = self.cts_3circle()
        elif n_e:
            if n_e == 1 and n_s == 0:
                allowed = self.cts_1ellipse(p)
            elif n_s == 0:
                allowed = self.cts_2ellipse()
        return allowed

    def cts_1point(self, p):
        a = self.picks[POINT][0]
        allowed = False
        if self.mode == FIRST:
            allowed = True
            if not self.forced:
                # Removing one of two references must also retire its preview.
                # A lone point is a first pick. The origin is an explicit pick.
                if self.indexes or self.special != NO_SPECIAL:
                    self.restart("Dimension")
                return True
            if a.geo == I.ROOT:
                return True
            self.restart("Add 'Distance to origin' constraint")
            self.create_distance(a.geo, a.pos, I.ROOT, I.START, p)
        if self.mode == SECOND:
            self.restart("Add lock constraint")
            self.special = BLOCK
            self.create_distance_xy("DistanceX", a.geo, a.pos, I.ROOT, I.START, p)
            self.create_distance_xy("DistanceY", a.geo, a.pos, I.ROOT, I.START, p)
            self.mode = RESET
        return allowed

    def cts_2point(self, p):
        a, b = self.picks[POINT][:2]
        allowed = False
        if self.mode == FIRST:
            self.restart("Add Distance constraint")
            self.create_distance(a.geo, a.pos, b.geo, b.pos, p)
            allowed = True
        if self.mode == SECOND:
            self.restart("Add 'Horizontal' constraints")
            self.create_horizontal(a.geo, a.pos, b.geo, b.pos)
        if self.mode == THIRD:
            self.restart("Add 'Vertical' constraints")
            self.create_vertical(a.geo, a.pos, b.geo, b.pos)
            self.mode = RESET
        return allowed

    def cts_1point_1line(self, p):
        a, ln = self.picks[POINT][0], self.picks[LINE][0]
        allowed = False
        if self.mode == FIRST:
            self.diam_watch = [(ln.geo, a.geo, a.pos)]
            self.diam_now = self.across_centerline(ln.geo, a.geo, a.pos, p)
            if self.diam_now:
                self.restart("Add diameter dimension")
                self.create_diameter(ln.geo, a.geo, a.pos, p)
            else:
                self.restart("Add point to line Distance constraint")
                self.create_distance(a.geo, a.pos, ln.geo, ln.pos, p)
            allowed = True
        if self.mode == SECOND:
            self.restart("Add Symmetry constraint")
            self.create_symmetry(ln.geo, I.START, ln.geo, I.END, a.geo, a.pos)
            self.mode = RESET
        return allowed

    def cts_3point(self):
        pts = self.picks[POINT]
        allowed = False
        arc = self._arc_of_points(pts)
        if arc is not None and self.mode == FIRST:
            # an arc's centre and both ends: its angle, as SolidWorks
            self.restart("Add angle constraint")
            self.create_arc_angle(arc, pts[-1].at)
            return True
        if self.mode == FIRST:
            self.restart("Add 'Horizontal' constraints")
            for a, b in zip(pts, pts[1:]):
                self.create_horizontal(a.geo, a.pos, b.geo, b.pos)
            allowed = True
        if self.mode == SECOND:
            self.restart("Add 'Vertical' constraints")
            for a, b in zip(pts, pts[1:]):
                self.create_vertical(a.geo, a.pos, b.geo, b.pos)
        if self.mode == THIRD:
            self.restart("Add Symmetry constraints")
            self.create_symmetry(pts[0].geo, pts[0].pos, pts[1].geo, pts[1].pos, pts[2].geo, pts[2].pos)
            self.mode = RESET
        return allowed

    def cts_4point(self):
        pts = self.picks[POINT]
        allowed = False
        if self.mode == FIRST:
            self.restart("Add 'Horizontal' constraints")
            for a, b in zip(pts, pts[1:]):
                self.create_horizontal(a.geo, a.pos, b.geo, b.pos)
            allowed = True
        if self.mode == SECOND:
            self.restart("Add 'Vertical' constraints")
            for a, b in zip(pts, pts[1:]):
                self.create_vertical(a.geo, a.pos, b.geo, b.pos)
            self.mode = RESET
        return allowed

    def cts_2point_1line(self, p):
        pts, ln = self.picks[POINT], self.picks[LINE][0]
        allowed = False
        if self.mode == FIRST:
            self.restart("Add Symmetry constraint")
            self.create_symmetry(pts[0].geo, pts[0].pos, pts[1].geo, pts[1].pos, ln.geo, ln.pos)
            allowed = True
        if self.mode == SECOND:
            self.restart("Add Distance constraints")
            for a in pts:
                self.create_distance(a.geo, a.pos, ln.geo, ln.pos, p)
            self.mode = RESET
        return allowed

    def cts_3point_1line(self, p):
        pts, ln = self.picks[POINT], self.picks[LINE][0]
        if self.mode == FIRST:
            self.restart("Add Distance constraints")
            for a in pts:
                self.create_distance(a.geo, a.pos, ln.geo, ln.pos, p)
            self.mode = RESET
            return True
        return False

    def cts_1point_1circle(self, p):
        a, c = self.picks[POINT][0], self.picks[CIRCLE][0]
        if self.mode == FIRST:
            self.restart("Add length constraint")
            self.create_arc_distance(a, c, p)
            self.mode = RESET
            return True
        return False

    def cts_2point_1circle(self, p):
        """SolidWorks: an arc and then both its ends dimension the arc's length."""
        pts, c = self.picks[POINT], self.picks[CIRCLE][0]
        ends = {(q.geo, q.pos) for q in pts}
        if self.mode == FIRST and ends == {(c.geo, I.START), (c.geo, I.END)} \
                and is_arc(geometry_of(self.sketch, c.geo)):
            self.restart("Add arc length constraint")
            self.create_arc_length(c.geo, p)
            self.mode = RESET
            return True
        return False

    def cts_1line(self, p):
        ln = self.picks[LINE][0]
        if ln.geo in (I.H_AXIS, I.V_AXIS):
            return True  # an axis can be picked, but has no length
        allowed = False
        if self.mode == FIRST:
            self.restart("Add length constraint")
            self.create_distance(ln.geo, I.START, ln.geo, I.END, p)
            allowed = True
        if self.mode == SECOND:
            if self.has_hv_block(ln.geo):
                self.mode = RESET
            else:
                self.restart("Add Horizontal constraint")
                self.create_horizontal(ln.geo, I.NONE, UNDEF, I.NONE)
        if self.mode == THIRD:
            self.restart("Add Vertical constraint")
            self.create_vertical(ln.geo, I.NONE, UNDEF, I.NONE)
        if self.mode == FOURTH:
            self.restart("Add Block constraint")
            self.add_relation(Sketcher.Constraint("Block", ln.geo))
            self.mode = RESET
        return allowed

    def cts_2line(self, p):
        a, b = self.picks[LINE][:2]
        allowed = False
        if self.mode == FIRST:
            self.restart("Add Angle constraint")
            self.create_angle(a.geo, b.geo, p)
            allowed = True
        if self.mode == SECOND:
            if not any(x.geo in (I.H_AXIS, I.V_AXIS) for x in (a, b)):
                self.restart("Add Equality constraint")
                self.create_equality(a.geo, b.geo)
            self.mode = RESET
        return allowed

    def cts_3line(self):
        lns = self.picks[LINE]
        if self.mode == FIRST:
            self.restart("Add Equality constraints")
            for a, b in zip(lns, lns[1:]):
                self.create_equality(a.geo, b.geo)
            self.mode = RESET
            return True
        return False

    def cts_1line_1circle(self, p):
        ln, c = self.picks[LINE][0], self.picks[CIRCLE][0]
        if self.mode == FIRST:
            self.restart("Add length constraint")
            self.create_arc_distance(ln, c, p)
            self.mode = RESET
            return True
        return False

    def cts_1line_2circle(self):
        ln, cs = self.picks[LINE][0], self.picks[CIRCLE]
        if self.mode == FIRST:
            self.restart("Add Symmetry constraints")
            self.create_symmetry(cs[0].geo, I.MID, cs[1].geo, I.MID, ln.geo, ln.pos)
            self.mode = RESET
            return True
        return False

    def cts_1circle(self, p):
        geo = self.picks[CIRCLE][0].geo
        g = geometry_of(self.sketch, geo)
        allowed = False
        # (the C++ asks the solver whether the arc's radius is still free; here the radius comes first)
        if self.mode == FIRST:
            self.restart("Add radius constraint")
            self.create_radius_diameter(geo, p, True)
            allowed = True
        if self.mode == SECOND:
            self.restart("Add radius constraint")
            self.create_radius_diameter(geo, p, False)
            if not is_arc(g):
                self.mode = RESET
        if self.mode == THIRD:
            self.restart("Add arc angle constraint")
            self.create_arc_angle(geo, p)
        if self.mode == FOURTH:
            self.restart("Add arc length constraint")
            self.create_arc_length(geo, p)
            self.mode = RESET
        return allowed

    def cts_2circle(self, p):
        a, b = self.picks[CIRCLE][:2]
        allowed = False
        if self.mode == FIRST:
            self.restart("Add length constraint")
            if a.shift != b.shift:
                # Shift at one of them: from the other's centre to its near (Min) or far (Max) edge
                other, edge = (b, a) if a.shift else (a, b)
                self.create_arc_distance(Pick(other.geo, I.MID, other.name), edge, p)
            elif a.shift:
                # Shift at both: edge to edge, each side its near (Min) or far (Max) edge
                self.create_distance(a.geo, a.pos, b.geo, b.pos, p)
                self.circle_sides(a, b)
            elif concentric_distance_on() and same_place(self.sketch, a.geo, I.MID, b.geo, I.MID):
                self.create_distance(a.geo, I.NONE, b.geo, I.NONE, p)   # SolidWorks: the gap between them
            else:
                self.create_centre_distance(a.geo, I.MID, b.geo, I.MID, p)   # SolidWorks: centre to centre
            allowed = True
        if self.mode == SECOND:
            self.restart("Add concentric and length constraint")
            if not self.create_coincidence(a.geo, I.MID, b.geo, I.MID):
                self.mode = THIRD
            else:
                self.create_distance(a.geo, a.pos, b.geo, b.pos, p)
        if self.mode == THIRD:
            self.restart("Add Equality constraint")
            self.create_equality(a.geo, b.geo)
            self.mode = RESET
        return allowed

    def cts_3circle(self):
        cs = self.picks[CIRCLE]
        if self.mode == FIRST:
            self.restart("Add Equality constraint")
            for a, b in zip(cs, cs[1:]):
                self.create_equality(a.geo, b.geo)
            self.mode = RESET
            return True
        return False

    def cts_1ellipse(self, p):
        pick = self.picks[ELLIPSE][0]
        if pick.geo < 0 or self.forced or not isinstance(
                geometry_of(self.sketch, pick.geo), (Part.Ellipse, Part.ArcOfEllipse)):
            return True  # Other conics can still be picked for a two-curve relation.
        self.restart("Dimension ellipse axis")
        sk = self.sketch
        curve = sk.Geometry[pick.geo]
        ellipse = curve.Ellipse if isinstance(curve, Part.ArcOfEllipse) else curve
        major = True  # A preselected curve has no click position.
        if pick.at is not None:
            delta = V(*pick.at, 0) - ellipse.Location
            major = (abs(delta.dot(ellipse.XAxis)) / ellipse.MajorRadius >=
                     abs(delta.dot(ellipse.YAxis)) / ellipse.MinorRadius)
        if self.mode == SECOND:
            major = not major
            self.mode = RESET
        role = "EllipseMajorDiameter" if major else "EllipseMinorDiameter"
        # Native Sketcher owns the link between the ellipse and its full diameter line.
        # Looking it up by owner and role also handles restored and reordered geometry.
        facades = sk.GeometryFacadeList
        constraints = sk.Constraints
        axes = {(c.Second, facades[c.First].InternalType): c.First for c in constraints
                if c.Type == "InternalAlignment" and 0 <= c.First < len(facades)}
        axis = axes.get((pick.geo, role))
        if axis is None and not major and isinstance(curve, Part.ArcOfEllipse):
            # Segment links every arc to one major axis, with one tip of
            # the source minor axis on each arc. Require both relations.
            shared = axes.get((pick.geo, "EllipseMajorDiameter"))
            if shared is not None:
                tips = {c.First for c in constraints if c.Type == "PointOnObject"
                        and c.Second == pick.geo and c.FirstPos in (1, 2)}
                axis = next((line for (owner, kind), line in axes.items()
                             if kind == role and line in tips
                             and axes.get((owner, "EllipseMajorDiameter")) == shared), None)
        if axis is None:
            start = 0.0 if major else math.pi / 2
            line = Part.LineSegment(ellipse.value(start), ellipse.value(start + math.pi))
            axis = sk.addGeometry(line, True)
            sk.addConstraint(Sketcher.Constraint("InternalAlignment:" + role, axis, pick.geo))
        length = 2 * (ellipse.MajorRadius if major else ellipse.MinorRadius)
        sk.addConstraint([Sketcher.Constraint("Distance", axis, length)])
        self.finish_dimension(pick.geo, UNDEF, p)
        return True

    def cts_2ellipse(self):
        es = self.picks[ELLIPSE]
        types = {type(geometry_of(self.sketch, e.geo)) for e in es}
        if types == {Part.ArcOfEllipse}:
            # Segments of one ellipse already share its major diameter.
            # Reject a redundant Equal before replacing the pending size.
            selected = {e.geo for e in es}
            owners = {}
            facades = self.sketch.GeometryFacadeList
            for c in self.sketch.Constraints:
                if (c.Type == "InternalAlignment" and c.Second in selected
                        and 0 <= c.First < len(facades)
                        and facades[c.First].InternalType == "EllipseMajorDiameter"):
                    if owners.setdefault(c.First, c.Second) != c.Second:
                        return False
        if len(types) == 1:
            self.restart("Add Equality constraint")
            for e in es[1:]:
                self.create_equality(es[0].geo, e.geo)
            return True
        return False

    # --- making the constraints -----------------------------------------------------------------------
    # A size goes in as a list: FreeCAD then leaves the solving to finish_dimension(). On its own it solves the sketch
    # three times for it, 0.6 s in a sketch with 475 relations. A size has the value it measures, so nothing moves.
    def add_relation(self, constraint):
        self.sketch.addConstraint(constraint)
        self.indexes.append(self.sketch.ConstraintCount - 1)
        self.sketch.solve()
        overdefined.solved()

    def create_distance(self, geo1, pos1, geo2, pos2, p):
        if geo1 == geo2 or (pos1 != I.NONE and pos2 != I.NONE):
            self.special = LINE_OR_POINTS_DISTANCE
        if same_place(self.sketch, geo1, pos1, geo2, pos2):
            return      # two points in one place (a point on the origin): no dimension, as SolidWorks
        made = distance_value(self.sketch, geo1, pos1, geo2, pos2)
        if made is None:
            return
        if made[0] < 1e-7:
            # A signed overlap is not a gap. Setting a positive datum on
            # it moves the centres and can change both radii.
            if made[0] < -1e-7:
                MB.status("The circle edges intersect. Pick the centers to dimension their spacing.")
            return
        self.sketch.addConstraint([made[1]])
        self.finish_dimension(geo1, geo2, p)

    def create_centre_distance(self, geo1, pos1, geo2, pos2, p):
        """A distance between two points (circle centres among them), without the horizontal and
        vertical switching a plain two-point distance has."""
        p1, p2 = self.sketch.getPoint(geo1, pos1), self.sketch.getPoint(geo2, pos2)
        if (p2 - p1).Length < 1e-7:
            return
        self.special = LINE_OR_POINTS_DISTANCE     # Horizontal / Vertical / Aligned by the pointer, as SolidWorks
        self.sketch.addConstraint([Sketcher.Constraint("Distance", geo1, pos1, geo2, pos2, (p2 - p1).Length)])
        self.finish_dimension(geo1, geo2, p)

    def circle_sides(self, a, b):
        """Two circles picked with Shift: SolidWorks' First and Second Arc Condition, Max for a
        circle picked on its side away from the other, Min (the edge distance kept) otherwise."""
        sk = self.sketch
        if not self.indexes:
            return
        index = self.indexes[-1]
        c = sk.Constraints[index]
        ga, gb = geometry_of(sk, a.geo), geometry_of(sk, b.geo)

        def far(pick, g, other):
            at = V(pick.at[0], pick.at[1], 0) if pick.at else g.Center
            return (at - g.Center).dot(g.Center - other.Center) > 0
        fa, fb = far(a, ga, gb), far(b, gb, ga)
        first, second = (fa, fb) if c.First == a.geo else (fb, fa)
        values = {"arc": "Max" if first else "Min", "arc2": "Max" if second else "Min"}
        if True:
            try:
                from .. import dimensionpm
                dimensionpm.set_style(sk, index, **values)
            except Exception as error:
                App.Console.PrintWarning("FreeCAD: arc Max: %s\n" % error)

    def create_arc_distance(self, other, c, p):
        """SolidWorks' dimension to an arc or circle: from its centre (Arc Condition Center); with
        Shift held at the arc's pick, to its near edge (Min) or far edge (Max) by which side of the
        centre the arc was picked on."""
        sk = self.sketch
        if not c.shift:
            if other.pos != I.NONE:
                self.create_centre_distance(other.geo, other.pos, c.geo, I.MID, p)
            else:
                # Apply the same zero-distance check as a point on a line.
                self.create_distance(c.geo, I.MID, other.geo, I.NONE, p)
            return
        g = geometry_of(sk, c.geo)
        if other.pos != I.NONE:
            q = sk.getPoint(other.geo, other.pos)
        else:
            ln = geometry_of(sk, other.geo)
            d = ln.EndPoint - ln.StartPoint
            d.normalize()
            q = ln.StartPoint + d * (g.Center - ln.StartPoint).dot(d)
        at = V(c.at[0], c.at[1], 0) if c.at else g.Center
        far = (at - g.Center).dot(g.Center - q) > 0
        if other.pos != I.NONE:
            self.create_distance(other.geo, other.pos, c.geo, c.pos, p)
        else:
            self.create_distance(c.geo, c.pos, other.geo, other.pos, p)
        if far and self.indexes:
            try:
                from .. import dimensionpm
                dimensionpm.set_style(sk, self.indexes[-1], arc="Max")
            except Exception as error:
                App.Console.PrintWarning("FreeCAD: arc Max: %s\n" % error)

    def update_angle_quadrant(self, p):
        """The angle follows the pointer round the lines' crossing (SolidWorks)."""
        sk = self.sketch
        index = self.indexes[-1]
        try:
            c = sk.Constraints[index]
        except Exception:
            return
        if c.Type != "Angle":
            return
        found = angle_for_pointer(sk, self.angle_lines[0], self.angle_lines[1], p)
        if found is None:
            return
        g1, p1, g2, p2, angle = found
        if (c.First, c.FirstPos, c.Second, c.SecondPos) == (g1, p1, g2, p2):
            return
        lines = self.angle_lines
        self.restart("Add Angle constraint")
        self.angle_lines = lines
        sk.addConstraint([Sketcher.Constraint("Angle", g1, p1, g2, p2, angle)])
        self.finish_dimension(g1, g2, p)

    def create_distance_xy(self, type, geo1, pos1, geo2, pos2, p):
        p1, p2 = self.sketch.getPoint(geo1, pos1), self.sketch.getPoint(geo2, pos2)
        value = (p2.y - p1.y) if type == "DistanceY" else (p2.x - p1.x)
        if value < -CONFUSION:
            geo1, geo2 = geo2, geo1
            pos1, pos2 = pos2, pos1
            value = -value
        self.sketch.addConstraint([Sketcher.Constraint(type, geo1, pos1, geo2, pos2, value)])
        self.finish_dimension(geo1, geo2, p)

    def create_radius_diameter(self, geo, p, first):
        g = geometry_of(self.sketch, geo)
        if g is None or not (is_circle(g) or is_arc(g)):
            return
        grp = App.ParamGet(DIMENSIONING_GROUP)
        diameter_on, radius_on = grp.GetBool("DimensioningDiameter", True), grp.GetBool("DimensioningRadius", True)
        circle = is_circle(g)
        if (first and radius_on and not diameter_on) or (not first and not radius_on and diameter_on) \
                or (first and radius_on and diameter_on and not circle) \
                or (not first and radius_on and diameter_on and circle):
            self.sketch.addConstraint([Sketcher.Constraint("Radius", geo, g.Radius)])
        else:
            self.sketch.addConstraint([Sketcher.Constraint("Diameter", geo, 2 * g.Radius)])
        self.finish_dimension(geo, UNDEF, p)

    def create_coincidence(self, geo1, pos1, geo2, pos2):
        if both_fixed(self.sketch, geo1, geo2):
            return False
        from . import topology
        if geo1 != geo2 and not topology.points_coincident(self.sketch, geo1, pos1, geo2, pos2):
            self.add_relation(Sketcher.Constraint("Coincident", geo1, pos1, geo2, pos2))
            return True
        return False

    def create_equality(self, geo1, geo2):
        if both_fixed(self.sketch, geo1, geo2):
            return
        g1, g2 = geometry_of(self.sketch, geo1), geometry_of(self.sketch, geo2)
        circles = (Part.Circle, Part.ArcOfCircle)
        ellipses = (Part.Ellipse, Part.ArcOfEllipse)
        if (is_line(g1) and not is_line(g2)) or (isinstance(g1, circles) and not isinstance(g2, circles)) \
                or (isinstance(g1, ellipses) and not isinstance(g2, ellipses)) \
                or (isinstance(g1, Part.ArcOfHyperbola) and not isinstance(g2, Part.ArcOfHyperbola)) \
                or (isinstance(g1, Part.ArcOfParabola) and not isinstance(g2, Part.ArcOfParabola)):
            MB.status("Wrong selection: select two or more edges of similar type")
            return
        self.add_relation(Sketcher.Constraint("Equal", geo1, geo2))

    def create_angle(self, geo1, geo2, p):
        found = calculate_angle(self.sketch, geo1, geo2)
        if found is None:
            return
        g1, p1, g2, p2, angle = found
        if angle == 0.0:
            # parallel lines: a distance instead
            lns = self.picks[LINE]
            self.diam_watch = [(lns[0].geo, lns[1].geo, I.START), (lns[1].geo, lns[0].geo, I.START)]
            self.diam_now = any(self.across_centerline(c_, g_, q_, p) for c_, g_, q_ in self.diam_watch)
            for cl, other in ((lns[0], lns[1]), (lns[1], lns[0])):
                if self.across_centerline(cl.geo, other.geo, I.START, p):
                    self.restart("Add diameter dimension")
                    self.create_diameter(cl.geo, other.geo, I.START, p)
                    return
            self.restart("Add Distance constraint")
            self.create_distance(lns[1].geo, I.START, lns[0].geo, lns[0].pos, p)
            return
        at = angle_for_pointer(self.sketch, geo1, geo2, p)
        if at is not None:
            g1, p1, g2, p2, angle = at
        self.sketch.addConstraint([Sketcher.Constraint("Angle", g1, p1, g2, p2, angle)])
        self.finish_dimension(g1, g2, p)
        self.angle_lines = (geo1, geo2)

    def across_centerline(self, cl, geo, pos, p):
        """SolidWorks' linear diameter: a dimension between a centerline and a point or a line
        beside it, with the pointer taken over to the centerline's other side, is the diameter
        (twice the distance), as on a revolve profile."""
        if cl < 0 or geo == cl:
            return False
        try:
            g = self.sketch.Geometry[cl]
            if not is_line(g) or not self.sketch.getConstruction(cl):
                return False
            q = self.sketch.getPoint(geo, pos)
        except Exception:
            return False
        a, b = g.StartPoint, g.EndPoint
        d = b - a
        if d.Length < CONFUSION:
            return False
        side = lambda v: d.x * (v.y - a.y) - d.y * (v.x - a.x)
        sq, sp = side(q), side(V(p[0], p[1], 0))
        return abs(sq) > CONFUSION * d.Length and sq * sp < 0

    def create_diameter(self, cl, geo, pos, p):
        """The diameter across centerline cl of point (geo, pos): FreeCAD measures it to a
        construction point mirrored over the centerline (held Symmetric about it)."""
        import Part
        g = self.sketch.Geometry[cl]
        a, b = g.StartPoint, g.EndPoint
        q = self.sketch.getPoint(geo, pos)
        d = b - a
        foot = a + d * ((q - a).dot(d) / d.dot(d))
        m = foot * 2 - q
        width = (m - q).Length
        mirror = self.sketch.addGeometry(Part.Point(m), True)
        self.sketch.addConstraint([Sketcher.Constraint("Symmetric", geo, pos, mirror, 1, cl),
                                   Sketcher.Constraint("Distance", geo, pos, mirror, 1, width)])
        self.diameter_across = (cl, mirror)
        self.finish_dimension(geo, mirror, p)

    def create_arc_length(self, geo, p):
        g = geometry_of(self.sketch, geo)
        if not is_arc(g):
            return
        self.sketch.addConstraint([Sketcher.Constraint("Distance", geo, (g.LastParameter - g.FirstParameter) * g.Radius)])
        self.finish_dimension(geo, UNDEF, p)

    def create_arc_angle(self, geo, p):
        g = geometry_of(self.sketch, geo)
        if not is_arc(g):
            return
        self.sketch.addConstraint([Sketcher.Constraint("Angle", geo, g.LastParameter - g.FirstParameter)])
        self.finish_dimension(geo, UNDEF, p)

    def create_horizontal(self, geo1, pos1, geo2, pos2):
        if len(self.picks[LINE]) == 1 and pos1 == I.NONE:
            g = geometry_of(self.sketch, geo1)
            if not is_line(g):
                return
            a, b = g.StartPoint, g.EndPoint
            if abs(a.x - b.x) < CONFUSION:  # an upright line would collapse: lay it down first
                b = a + V((b - a).Length, 0, 0)
                self.sketch.moveGeometry(geo1, I.END, b, False)
            self.add_relation(Sketcher.Constraint("Horizontal", geo1))
            return
        if both_fixed(self.sketch, geo1, geo2):
            return
        self.add_relation(Sketcher.Constraint("Horizontal", geo1, pos1, geo2, pos2))

    def create_vertical(self, geo1, pos1, geo2, pos2):
        if len(self.picks[LINE]) == 1 and pos1 == I.NONE:
            g = geometry_of(self.sketch, geo1)
            if not is_line(g):
                return
            a, b = g.StartPoint, g.EndPoint
            if abs(a.y - b.y) < CONFUSION:
                b = a + V(0, (b - a).Length, 0)
                self.sketch.moveGeometry(geo1, I.END, b, False)
            self.add_relation(Sketcher.Constraint("Vertical", geo1))
            return
        if both_fixed(self.sketch, geo1, geo2):
            return
        self.add_relation(Sketcher.Constraint("Vertical", geo1, pos1, geo2, pos2))

    def create_symmetry(self, geo1, pos1, geo2, pos2, geo3, pos3):
        if geo3 == UNDEF or both_fixed(self.sketch, geo1, geo2) and is_fixed(self.sketch, geo3):
            return
        if pos3 == I.NONE:
            self.add_relation(Sketcher.Constraint("Symmetric", geo1, pos1, geo2, pos2, geo3))
        else:
            self.add_relation(Sketcher.Constraint("Symmetric", geo1, pos1, geo2, pos2, geo3, pos3))

    def has_hv_block(self, geo):
        return any(c.Type in ("Horizontal", "Vertical", "Block") and c.First == geo and c.Second == UNDEF
                   for c in self.sketch.Constraints)

    # --- after a dimension was added -----------------------------------------------------------------
    def finish_dimension(self, geo1, geo2, p):
        sk = self.sketch
        index = sk.ConstraintCount - 1
        fixed = is_fixed(sk, geo1) if geo2 == UNDEF else both_fixed(sk, geo1, geo2)
        if fixed:
            sk.setDriving(index, False)
        # The same solve supplies the redundancy lists and the geometry
        # for placement. Only a driving-state change needs another solve.
        sk.solve()
        overdefined.solved()
        if not fixed and self.make_driven_if_over_defining(index):
            self.over_defining.append(index)
            sk.solve()
        self.indexes.append(index)
        self._labels_dirty = True
        self.place(index, p, offset=False)

    def make_driven_if_over_defining(self, index):
        """makeDrivenIfOverDefining (06/12b): a dimension the solver reports redundant or
        conflicting becomes driven while it is placed; with the prompt off and DrivenWhenOverDefining
        off it stays driving."""
        prompt = MB.prompt_driven_state()
        if not prompt and not MB.driven_when_over_defining():
            return False
        sk = self.sketch
        c = sk.Constraints[index]
        if c.Type not in DIMENSIONAL or not c.Driving:
            return False
        # finish_dimension has just solved this constraint.
        spare = holdstill._spare(sk)
        if not spare:
            return False
        sk.setDriving(index, False)
        if index + 1 not in spare:
            # FreeCAD can name an older relation of the group: it is this one when the sketch is sound without it
            sk.solve()
            if holdstill._spare(sk):
                sk.setDriving(index, True)
                sk.solve()
                return False
        if not prompt:
            MB.status("Dimension added as driven: a driving dimension would over-define the sketch")
        return True

    def view_offset(self):
        """moveConstraint's OffsetConstraint: 1 % of the view's width plus height."""
        box = self._view_box()
        if box is None:
            return 0.0
        w, h = (box[2] - box[0]) / 1.2, (box[3] - box[1]) / 1.2
        return (w + h) * 0.01

    def place(self, index, p, offset=True):
        sk = self.sketch
        try:
            c = sk.Constraints[index]
        except Exception:
            return
        if c.Type == "Diameter" and c.First >= 0 and offset:
            from .. import dimdisplay
            self._side_diameter = None
            g = geometry_of(sk, c.First)
            if is_circle(g) and dimdisplay.side_projection(V(p[0], p[1], 0) - g.Center, g.Radius):
                # Keep the cursor position in polar form. The view offset is for
                # text beyond a radial leader, not for a line between tangents.
                self._side_diameter = index
                offset = False
        found = label_for(sk, c, p, self.view_offset() if offset else 0.0)
        if found is None:
            return
        distance, position = found
        if (position is not None and c.Type in ("Distance", "DistanceX", "DistanceY")
                and self.special != BLOCK and self.pixel > 0):
            # The text stands where the pointer is. A text that would lie on an
            # arrow goes to the clear place next to it: between the arrows when
            # it fits there, else outside. ViewMath.pixel_size already uses
            # logical pixels; no devicePixelRatioF here.
            px = self.pixel
            digits = max(6, len("%.3f" % abs(c.Value)))
            margin = px * (12.0 + 5.5 * digits)
            half = abs(c.Value) * 0.5
            along = abs(position)
            if half >= margin:
                side = -1.0 if position < 0.0 else 1.0
                if half - margin < along <= half:
                    along = half - margin
                elif half < along < half + margin:
                    along = half + margin
            else:
                # Too short for the text: it stays on the side of the first
                # placement move. A one-pixel crossing of the midpoint must not
                # flip it to the opposite side of the cursor.
                side = self._text_side
                if side is None:
                    side = -1.0 if position < 0.0 else 1.0
                    # The defining click often lies over another dimension.
                    # Leave that end clear when the value must sit outside.
                    if abs(along - half) <= min(8.0 * px, half):
                        side = -side
                    self._text_side = side
                elif position * side < -(half + margin):
                    side = -side
                    self._text_side = side
                along = max(side * position, half + margin)
            position = side * along
        try:
            if not _same_label(c.LabelDistance, distance):
                sk.setLabelDistance(index, distance)
                self._labels_dirty = True
            if position is not None and not _same_label(c.LabelPosition, position):
                sk.setLabelPosition(index, position)
                self._labels_dirty = True
        except Exception as _fw_err:
            _fw_log("fwsketch/dimension.py:1613", _fw_err)

    def move_constraints(self, p):
        if not self.indexes:
            return
        sk = self.sketch
        last = sk.ConstraintCount - 1
        for index in self.indexes:
            try:
                c = sk.Constraints[index]
            except Exception:
                continue
            if c.Type not in DIMENSIONAL:
                continue
            at = p
            if self.special == BLOCK and self.picks[POINT]:
                a = self.picks[POINT][0]
                q = sk.getPoint(a.geo, a.pos)
                at = (p[0], q.y) if index == last else (q.x, p[1])
            # A size between two arrows follows the pointer on either side
            # of the sketch, slanted ones and distances to a line too.
            # Applying the view offset here shifted both preview and
            # placement by about 25 px, even at high zoom.
            linear = c.Type in ("Distance", "DistanceX", "DistanceY") and self.special != BLOCK
            self.place(index, at, offset=not linear)
        if not getattr(self, "_labels_dirty", False):
            return
        if self._move_labels():
            self._labels_dirty = False
            return
        try:
            sk.solve()   # FreeCAD redraws the dimensions on the solver's signal (moveConstraint's draw)
            self._labels_dirty = False
        except Exception as _fw_err:
            _fw_log("fwsketch/dimension.py:1636", _fw_err)

    def _move_labels(self):
        """Puts the labels where place() said, straight into FreeCAD's drawing. FreeCAD itself draws them anew only when
        the sketch is solved, 0.2 s for each move of the pointer in a sketch with 475 relations. For lengths only: the
        other sizes are drawn from more than these two numbers. False when a solve has to do it."""
        try:
            from . import glyphrows
            constraints = self.sketch.Constraints
            group = glyphrows.find(self.view)[1]
            if group is None or group.getNumChildren() != len(constraints):
                return False
            todo = []
            for index in self.indexes:
                c = constraints[index]
                if c.Type not in DIMENSIONAL:
                    continue
                label = glyphrows.label_of(group.getChild(index)) if c.Type in _LENGTHS and c.Second != UNDEF else None
                if label is None or str(label.getField("datumtype").get()) != c.Type.upper():
                    return False
                todo.append((label, c))
            for label, c in todo:
                label.getField("param1").setValue(c.LabelDistance)
                label.getField("param2").setValue(c.LabelPosition)
            return bool(todo)
        except Exception as _fw_err:
            _fw_log("fwsketch/dimension.py:move-labels", _fw_err)
            return False

    def update_distance_type(self, p):
        sk = self.sketch
        if not self.indexes:
            return
        current = sk.Constraints[sk.ConstraintCount - 1].Type
        pts, lns, cir = self.picks[POINT], self.picks[LINE], self.picks[CIRCLE]
        if cir:
            # a circle's centre with another centre or a point (dimension review 11-19): the two points
            if lns or any(q.shift for q in cir) or len(pts) + len(cir) != 2:
                return
            ends = [(q.geo, q.pos) for q in pts] + [(q.geo, I.MID) for q in cir]
            wanted = self.forced or distance_type_for(point_of(sk, *ends[0]), point_of(sk, *ends[1]), p)
            if wanted is None or wanted == current:
                return
            self.restart("Add Distance constraint" if wanted == "Distance" else "Add %s constraint" % wanted)
            if wanted == "Distance":
                self.create_centre_distance(ends[0][0], ends[0][1], ends[1][0], ends[1][1], p)
            else:
                self.special = LINE_OR_POINTS_DISTANCE
                self.create_distance_xy(wanted, ends[0][0], ends[0][1], ends[1][0], ends[1][1], p)
            return
        if self.forced and len(lns) == 1 and len(pts) == 1:
            # fix286: Horizontal / Vertical Dimension on a line and a point measures the horizontal /
            # vertical gap between them (SolidWorks), taken from the line end nearer the point
            q = point_of(sk, pts[0].geo, pts[0].pos)
            a, b = point_of(sk, lns[0].geo, I.START), point_of(sk, lns[0].geo, I.END)
            end = I.START if math.hypot(q[0] - a[0], q[1] - a[1]) <= math.hypot(q[0] - b[0], q[1] - b[1]) else I.END
            last = sk.Constraints[sk.ConstraintCount - 1]
            if current == self.forced and pts[0].geo in (last.First, last.Second, getattr(last, "Third", None)):
                return
            self.restart("Add %s constraint" % self.forced)
            self.special = LINE_OR_POINTS_DISTANCE
            self.create_distance_xy(self.forced, pts[0].geo, pts[0].pos, lns[0].geo, end, p)
            return
        if len(lns) == 1:
            pnt1, pnt2 = point_of(sk, lns[0].geo, I.START), point_of(sk, lns[0].geo, I.END)
        elif len(pts) == 1:
            pnt1, pnt2 = point_of(sk, pts[0].geo, pts[0].pos), (0.0, 0.0)
        elif len(pts) >= 2:
            pnt1, pnt2 = point_of(sk, pts[0].geo, pts[0].pos), point_of(sk, pts[1].geo, pts[1].pos)
        else:
            return
        wanted = self.forced or distance_type_for(pnt1, pnt2, p)
        if wanted is None or wanted == current:
            return
        if wanted == "Distance":
            self.restart("Add Distance constraint")
            if len(lns) == 1:
                self.create_distance(lns[0].geo, I.START, lns[0].geo, I.END, p)
            elif len(pts) == 1:
                self.create_distance(pts[0].geo, pts[0].pos, I.ROOT, I.START, p)
            else:
                self.create_distance(pts[0].geo, pts[0].pos, pts[1].geo, pts[1].pos, p)
        else:
            self.restart("Add %s constraint" % wanted)
            self.special = LINE_OR_POINTS_DISTANCE
            if len(lns) == 1:
                self.create_distance_xy(wanted, lns[0].geo, I.START, lns[0].geo, I.END, p)
            elif len(pts) == 1:
                self.create_distance_xy(wanted, pts[0].geo, pts[0].pos, I.ROOT, I.START, p)
            else:
                self.create_distance_xy(wanted, pts[0].geo, pts[0].pos, pts[1].geo, pts[1].pos, p)

    # --- the placing click ------------------------------------------------------------------------------
    def _place_release(self, p, model_pos):
        if self._waiting_for_target():
            MB.status("Select a second point, a line or the origin.")
            return
        # The last move can be coalesced. A placing click must still pick
        # the projection and label position at release. Leave programmatic
        # picks and the right-click orientation lock alone.
        if (model_pos is not None and self.indexes and not self.aborted()
                and not self._finalizing and not MB.editor_open()):
            if self.special == LINE_OR_POINTS_DISTANCE:
                self.last_pos = p
                if not self.orientation_locked():
                    self.update_distance_type(p)
                self.move_constraints(p)
            elif len(self.indexes) == 1:
                kind = self.sketch.Constraints[self.indexes[0]].Type
                if kind == "Angle" and getattr(self, "angle_lines", None) and not self.orientation_locked():
                    self.update_angle_quadrant(p)
                if kind in ("Diameter", "Radius", "Distance", "Angle"):
                    self.move_constraints(p)
        self.finalize()

    def finalize(self):
        """Place the current dimension once, even if its dialog runs a nested event loop."""
        if self._finalizing or MB.editor_open():
            return
        self._finalizing = True
        try:
            self._finalize()
        finally:
            self._finalizing = False

    def _finalize(self):
        if self._another_edit():
            return
        sk = self.sketch
        if self.aborted():
            self.reset_tool()
            return
        left_driving = []
        for index in self.over_defining:
            choice = MB.settle_over_defining(sk, index)
            if choice == MB.CANCEL:
                self.reset_tool()
                return
            if choice == MB.DRIVING:
                left_driving.append(index)
        index = self._side_diameter
        if index is not None and index in self.indexes and sk.Constraints[index].Type == "Diameter":
            # Save the existing Linear display option once in the same Undo step.
            from .. import dimdisplay
            dimdisplay.change_kind(sk, index, "Linear")
        show = param_bool(SKETCHER_GROUP, "ShowDialogOnDistanceConstraint", True)
        keep = param_bool(SKETCHER_GROUP, "KeepDimensionOnCancel", True)
        self._pm_placement = None
        target = None
        for index in self.indexes:
            try:
                c = sk.Constraints[index]
                self.placed.append((c.Type, c.Value, c.Driving))
                if c.Type in DIMENSIONAL:
                    from .. import dimensionpm
                    target = index, dimensionpm._dimension_target(sk, c)
            except Exception as _fw_err:
                _fw_log("fwsketch/dimension.py:1696", _fw_err)
        if keep:
            self.commit()
        handled = False
        for index in reversed(self.indexes):
            try:
                c = sk.Constraints[index]
            except Exception:
                continue
            if show and c.Type in DIMENSIONAL and c.Driving and index not in left_driving:
                handled = True
                if keep:
                    self.doc.openTransaction("Modify sketch constraints")
                    self._transaction_id = self._current_id()
                    self.open = True
                box = MB.ModifyBox(sk, index)
                box.scale_first = True
                box.own_transaction = keep      # its "Modify sketch constraints" step: dropped when untouched
                ok = box.run()
                if box.scaled_by:
                    self.events.append(("scaled", round(box.scaled_by, 6)))
                self.open = False  # the box committed or aborted
                self.events.append(("box", index, ok))
                if not ok:
                    break
        if not handled and not keep:
            self.commit()
        if TB.active() is not self:
            return
        if continuous_mode():
            # A cancelled Modify can discard the constraint. A kept edit
            # can rename it. Hand the panel only the surviving dimension.
            if target is not None and (keep or not handled or ok):
                index, before = target
                try:
                    after = dimensionpm._dimension_target(sk, sk.Constraints[index])
                    if before[0] == after[0] and before[2:] == after[2:]:
                        self._pm_placement = index, after
                except (IndexError, RuntimeError, ReferenceError, AttributeError, ValueError) as error:
                    _fw_log("dimension.py:placed dimension", error)
            self.reset_tool()
        else:
            self.end()


def start_dimension(forced=None):
    """Smart Dimension on the sketch being edited; picked elements of the sketch come along.
    forced "DistanceX" / "DistanceY" (fix285): SolidWorks' Horizontal / Vertical Dimension, the same
    tool (dimension follows the pointer, the click places it, the Modify box) with only that distance."""
    gdoc, sketch = TB.edited_sketch()
    names = []
    try:
        for sel in Gui.Selection.getSelectionEx():
            if sel.Object == sketch:
                names.extend(sel.SubElementNames)
    except Exception as _fw_err:
        _fw_log("fwsketch/dimension.py:1738", _fw_err)
    tool = DimensionTool(gdoc, sketch, names)
    tool.forced = forced
    tool.begin()
    return tool
