# SPDX-License-Identifier: LGPL-2.1-or-later
"""Trim Entities on stock FreeCAD (DrawSketchHandlerTrimming with package 31's two right-click
options from SolidWorks' Trim menu, Mod/Sketcher/General, read live):

- TrimKeepAsConstruction, "Keep trimmed entities as construction geometry": the piece the trim takes
  away comes back as construction geometry (lines, circles, arcs), in the same undo step.
- TrimIgnoreConstruction, "Ignore trimming of construction geometry": construction curves get no
  trim markers and are not trimmed.
- Package 38 (SolidWorks recording a5defa94): trimming a segment that carries a midpoint or an
  equal length relation asks "Trim Entities" Yes/No first, as the trim deletes the relation.

The pointer picks through FreeCAD's preselection, as the C++ does; the two trim markers sit at the
nearest cut points on either side of the pointer along the curve (its ends when there is none);
the click runs SketchObject.trim inside one "Trim edge" step; the tool stays on until Esc or a
right click, as FreeCAD's."""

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
from PySide import QtCore, QtWidgets

from .vec import sub, add, mul, length, dot
from .toolbase import SketchTool, GENERAL_GROUP, param_bool, edited_sketch, other_buttons
from . import toolbase as TB
from . import holdstill

EPS = 1e-7
TWO_PI = 2.0 * math.pi
TRIMMABLE = ("Part::GeomLineSegment", "Part::GeomArcOfCircle", "Part::GeomCircle", "Part::GeomEllipse",
             "Part::GeomArcOfEllipse", "Part::GeomBSplineCurve", "Part::GeomArcOfHyperbola", "Part::GeomArcOfParabola")
KEEPABLE = ("Part::GeomLineSegment", "Part::GeomArcOfCircle", "Part::GeomCircle")


def keep_as_construction():
    return param_bool(GENERAL_GROUP, "TrimKeepAsConstruction", False)


def shift_extends():
    """Power trim with Shift held extends the entities the stroke crosses (SOLIDWORKS "Extending with
    Power Trim"). On by default: User parameter .../Sketcher/General, FwPowerTrimShiftExtend."""
    return param_bool(GENERAL_GROUP, "FwPowerTrimShiftExtend", False)


def closest_drag_extends():
    """Trim to closest: pressing on a line or arc and dragging past its end extends it to the
    closest entity it meets (SOLIDWORKS Trim to closest drag), in place of a Power trim stroke.
    Off by default: User parameter .../Sketcher/General, FwTrimClosestDragExtends."""
    return param_bool(GENERAL_GROUP, "FwTrimClosestDragExtends", False)


def shift_held():
    try:
        return bool(QtWidgets.QApplication.keyboardModifiers() & QtCore.Qt.ShiftModifier)
    except Exception:
        return False


def ignore_construction():
    return param_bool(GENERAL_GROUP, "TrimIgnoreConstruction", False)


def V(p):
    return App.Vector(p[0], p[1], 0)


def pt(v):
    return (v.x, v.y)


# --- parameters along a curve -------------------------------------------------------------------
def ccw(a, b):
    """Counter-clockwise sweep from angle a to angle b, in [0, 2 pi)."""
    d = math.fmod(b - a, TWO_PI)
    return d + TWO_PI if d < 0 else d


def _arc_angle(geo):
    """World angle at the counter-clockwise start, including rotated local axes."""
    p = geo.StartPoint if geo.Axis.z >= 0 else geo.EndPoint
    c = geo.Center
    return math.atan2(p.y - c.y, p.x - c.x)


def param_of(geo, p):
    """Where p lies along geo: a line's 0..1 from start to end, a circle's angle, an arc's sweep from
    its start (0..its angle). None for other curves."""
    t = geo.TypeId
    if t == "Part::GeomLineSegment":
        a, b = pt(geo.StartPoint), pt(geo.EndPoint)
        d = sub(b, a)
        l2 = dot(d, d)
        return dot(sub(p, a), d) / l2 if l2 > EPS else 0.0
    if t == "Part::GeomCircle":
        c = pt(geo.Center)
        return math.atan2(p[1] - c[1], p[0] - c[0]) % TWO_PI
    if t == "Part::GeomArcOfCircle":
        c = pt(geo.Center)
        return ccw(_arc_angle(geo), math.atan2(p[1] - c[1], p[0] - c[0]))
    return None


def param_range(geo):
    t = geo.TypeId
    if t == "Part::GeomLineSegment":
        return 0.0, 1.0
    if t == "Part::GeomCircle":
        return 0.0, TWO_PI
    if t == "Part::GeomArcOfCircle":
        return 0.0, ccw(geo.FirstParameter, geo.LastParameter)
    return None


def point_at(geo, u):
    t = geo.TypeId
    if t == "Part::GeomLineSegment":
        a, b = pt(geo.StartPoint), pt(geo.EndPoint)
        return add(a, mul(sub(b, a), u))
    c, r = pt(geo.Center), geo.Radius
    angle = u if t == "Part::GeomCircle" else _arc_angle(geo) + u
    return (c[0] + r * math.cos(angle), c[1] + r * math.sin(angle))


def same_curve(a, b):
    """b lies on a's curve (a collinear segment, or an arc of the same circle)."""
    if a.TypeId == "Part::GeomLineSegment":
        if b.TypeId != "Part::GeomLineSegment":
            return False
        d = sub(pt(a.EndPoint), pt(a.StartPoint))
        l = length(d)
        if l < EPS:
            return False
        n = (-d[1] / l, d[0] / l)
        return all(abs(dot(sub(pt(q), pt(a.StartPoint)), n)) < 1e-6 for q in (b.StartPoint, b.EndPoint))
    if a.TypeId in ("Part::GeomCircle", "Part::GeomArcOfCircle"):
        return b.TypeId in ("Part::GeomCircle", "Part::GeomArcOfCircle") and \
            length(sub(pt(a.Center), pt(b.Center))) < 1e-6 and abs(a.Radius - b.Radius) < 1e-6
    return False


def curve_key(g):
    """Identifies a piece by its ends (a circle by its centre and radius)."""
    if g.TypeId == "Part::GeomCircle":
        return ("circle", round(g.Center.x, 5), round(g.Center.y, 5), round(g.Radius, 5))
    return (round(g.StartPoint.x, 5), round(g.StartPoint.y, 5), round(g.EndPoint.x, 5), round(g.EndPoint.y, 5))


def covered_range(original, piece):
    """The parameter interval of original that piece covers, in original's parameters."""
    if original.TypeId == "Part::GeomLineSegment":
        u = sorted((param_of(original, pt(piece.StartPoint)), param_of(original, pt(piece.EndPoint))))
        return (max(0.0, u[0]), min(1.0, u[1]))
    if piece.TypeId == "Part::GeomCircle":
        return param_range(original)
    # an arc of the same circle: its counter-clockwise sweep in the original's parameter
    origin = 0.0 if original.TypeId == "Part::GeomCircle" else _arc_angle(original)
    a0 = ccw(origin, _arc_angle(piece))
    if TWO_PI - a0 < EPS:
        a0 = 0.0
    return (a0, a0 + ccw(piece.FirstParameter, piece.LastParameter))


def complement(total, intervals, periodic):
    """What is left of total once intervals are taken out; on a periodic range intervals may wrap."""
    lo, hi = total
    cuts = []
    for a, b in intervals:
        if periodic:
            a %= hi
            b = a + (b - a)
            if b > hi:
                cuts.append((a, hi))
                cuts.append((0.0, b - hi))
                continue
        cuts.append((max(lo, a), min(hi, b)))
    cuts.sort()
    out = []
    at = lo
    for a, b in cuts:
        if a - at > 1e-6:
            out.append((at, a))
        at = max(at, b)
    if hi - at > 1e-6:
        out.append((at, hi))
    return out


def removed_pieces(original, remaining):
    """The parts of original (a line, circle or arc) that the curves in remaining do not cover, as
    new construction-ready geometry (makeTrimmedPiece of package 31, worked out from the result)."""
    if original.TypeId not in KEEPABLE:
        return []
    total = param_range(original)
    on_curve = [g for g in remaining if same_curve(original, g)]
    if any(g.TypeId == "Part::GeomCircle" for g in on_curve):
        return []
    periodic = original.TypeId == "Part::GeomCircle"
    gaps = complement(total, [covered_range(original, g) for g in on_curve], periodic)
    if periodic and not on_curve:
        return [Part.Circle(original.Center, App.Vector(0, 0, 1), original.Radius)]
    out = []
    for a, b in gaps:
        if original.TypeId == "Part::GeomLineSegment":
            p, q = point_at(original, a), point_at(original, b)
            if length(sub(q, p)) > 1e-6:
                out.append(Part.LineSegment(V(p), V(q)))
        else:
            if b - a < 1e-6:
                continue
            start = a if periodic else _arc_angle(original) + a
            circle = Part.Circle(original.Center, App.Vector(0, 0, 1), original.Radius)
            out.append(Part.ArcOfCircle(circle, start, start + (b - a)))
    return out


# --- the pick and the cut points --------------------------------------------------------------
REACH = 6.0         # pixels: a curve this near is meant where FreeCAD finds an end point first


def hovered_edge(sketch, pointer=None, pixel=0.0, usable=None):
    """The sketch's own edge under the pointer (FreeCAD's preselection) as a geo index, or None.

    FreeCAD finds an end point from about 11 pixels away, before the curve it belongs to. A tool that works on curves
    gives the pointer (sketch x, y), the size of a pixel there and usable(geo, curve): near an end point it then
    gets the curve beside the pointer."""
    subs = TB.preselected_subs(sketch)
    sub = subs[0] if subs else ""
    if pointer is not None and sub.startswith("Vertex"):
        return curve_beside(sketch, pointer, REACH * pixel, usable)
    if not sub.startswith("Edge"):
        return None
    try:
        return int(sub[4:]) - 1
    except ValueError:
        return None


def curve_beside(sketch, p, reach, usable=None):
    """The curve nearest to p, no further than reach, among those usable(geo, curve) takes; or None."""
    best = None
    for geo, curve in enumerate(sketch.Geometry):
        gap = distance(curve, p)
        if gap is not None and gap <= reach and (best is None or gap < best[0]) and (usable is None or usable(geo, curve)):
            best = gap, geo
    return best[1] if best is not None else None


def distance(geo, p):
    """How far p is from the curve geo, None for a point."""
    if geo.TypeId == "Part::GeomPoint":
        return None
    span = param_range(geo)
    try:
        if span is None:
            return geo.toShape().distToShape(Part.Vertex(V(p)))[0]
        u, end = param_of(geo, p), span[1]
        if geo.TypeId == "Part::GeomLineSegment":
            return length(sub(point_at(geo, min(max(u, 0.0), 1.0)), p))
        if u <= end:
            return length(sub(point_at(geo, u), p))
        return min(length(sub(point_at(geo, at), p)) for at in (0.0, end))
    except Exception as err:
        _fw_log("fwsketch/trim.py:distance", err)
        return None


def inside(geo, p, step):
    """p, moved onto the curve and at least step away from its ends when it is at an end or past it: a point there
    belongs to no piece, and nothing would be trimmed. Lines and arcs of circles."""
    if geo.TypeId not in KEEPABLE[:2]:
        return p
    u, end = param_of(geo, p), param_range(geo)[1]
    if u > end and length(sub(p, point_at(geo, 0.0))) < length(sub(p, point_at(geo, end))):
        u = 0.0                             # an arc's angle goes round: this is just before its start
    size = end * geo.Radius if geo.TypeId == KEEPABLE[1] else length(sub(pt(geo.EndPoint), pt(geo.StartPoint)))
    margin = end * min(step / size, 0.5) if size > EPS else 0.5 * end
    kept = min(max(u, margin), end - margin)
    return p if kept == u else point_at(geo, kept)


def near_curve(geo, p, tolerance):
    """Whether p lies within tolerance of the curve geo."""
    try:
        return geo.toShape().distToShape(Part.Vertex(V(p)))[0] <= tolerance
    except Exception:
        return True


def is_construction(sketch, geo):
    try:
        return bool(sketch.getConstruction(geo))
    except Exception:
        return bool(sketch.Geometry[geo].Construction)


def _can_trim(sketch, geo, curve, facades, ignore):
    if curve.TypeId not in TRIMMABLE:
        return False
    try:
        # On 26.3 internal axes and spline controls are exposed by the
        # facade list. A construction line drawn by the user is distinct.
        facade = facades[geo] if facades is not None else sketch.getGeometryFacade(geo)
        if facade.InternalType != "None":
            return False
    except Exception as err:
        _fw_log("fwsketch/trim.py:internal", err)
        return False
    return not (ignore and is_construction(sketch, geo))


def trimmable(sketch, geo, geometry=None):
    if geo is None or geo < 0 or geo >= sketch.GeometryCount:
        return False
    return _can_trim(sketch, geo, (sketch.Geometry if geometry is None else geometry)[geo],
                     getattr(sketch, "GeometryFacadeList", None), ignore_construction())


def cut_params(sketch, geo, geometry=None):
    """Parameters along geo of every crossing with another curve of the sketch (external too)."""
    if geometry is None:
        geometry = sketch.Geometry
    g = geometry[geo]
    from . import unseen
    skip = unseen.ids(sketch)               # an ellipse's axes, a spline's circles, hidden helpers: nobody drew them
    others = [h for i, h in enumerate(geometry) if i != geo and i not in skip]
    try:
        # The first two external entries are the coordinate axes.
        # SketchObject.trim ignores both, but uses real external references.
        others += sketch.ExternalGeo[2:]
    except Exception as _fw_err:
        _fw_log("fwsketch/trim.py:252", _fw_err)
    out = []
    for h in others:
        try:
            points = g.intersect(h)
        except Exception:
            continue
        for p in points:
            u = param_of(g, (p.X, p.Y) if hasattr(p, "X") else (p.x, p.y))
            if u is not None:
                out.append(u)
    # Several edges can meet at one point. One unique intersection
    # cannot delimit a removable portion of a closed circle.
    unique = []
    for u in sorted(out):
        if not unique or u - unique[-1] > 1e-12:
            unique.append(u)
    if g.TypeId == "Part::GeomCircle" and len(unique) > 1 and unique[0] + TWO_PI - unique[-1] <= 1e-12:
        unique.pop()
    return unique


def trim_points(sketch, geo, pointer, geometry=None):
    """The two markers: the nearest cuts on either side of the pointer along geo, else its ends
    (seekTrimPoints as the C++ handler shows it); None when geo is not a line, circle or arc."""
    if geometry is None:
        geometry = sketch.Geometry
    g = geometry[geo]
    rng = param_range(g)
    if rng is None:
        return None
    u = param_of(g, pointer)
    cuts = cut_params(sketch, geo, geometry)
    periodic = g.TypeId == "Part::GeomCircle"
    before = [c for c in cuts if c <= u]
    after = [c for c in cuts if c > u]
    if periodic:
        if len(cuts) < 2:
            return None
        a = before[-1] if before else cuts[-1]
        b = after[0] if after else cuts[0]
    else:
        a = before[-1] if before else rng[0]
        b = after[0] if after else rng[1]
    return [point_at(g, a), point_at(g, b)]


RELATION_LOSS_TEXT = ("The sketch segment being trimmed has a midpoint or equal length or equidistant or "
                      "polyline intersection relation. Trimming the segment will delete the relation. "
                      "Do you want to continue?")


def loses_relation(sketch, geo):
    """A midpoint (Symmetric about its own ends) or Equal relation on a line segment goes with the
    trim. SolidWorks asks only for a sketch segment (a line): an arc or circle trims without the box
    (tester, Beginners 1)."""
    try:
        if sketch.Geometry[geo].TypeId != "Part::GeomLineSegment":
            return False
    except Exception:
        return False
    for c in sketch.Constraints:
        if c.Type == "Symmetric" and c.First == geo and c.Second == geo:
            return True
        if c.Type == "Equal" and geo in (c.First, c.Second):
            return True
    return False


def confirm_relation_loss(parent=None):
    """SolidWorks' "Trim Entities" question; True to go on (package 38)."""
    box = QtWidgets.QMessageBox(QtWidgets.QMessageBox.Question, "Trim Entities", RELATION_LOSS_TEXT,
                                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No, parent or Gui.getMainWindow())
    box.setObjectName("TrimDeletesRelation")
    box.setDefaultButton(QtWidgets.QMessageBox.Yes)
    box.show()
    box.raise_()
    box.activateWindow()
    answer = box.exec()
    App.Console.PrintLog("FreeCAD Trim: Trim Entities question answered %s\n" % answer)
    return answer == QtWidgets.QMessageBox.Yes


# --- the tool ----------------------------------------------------------------------------------
# The Trim PropertyManager while it is in one of its own modes (Corner, Trim away inside/outside):
# a click on an entity goes to it (page.own_pick(geo, (x, y)) -> True when it took the click), and
# a drag does no Power trim
PAGE = None


def _page_mode():
    page = PAGE
    try:
        return page if page is not None and page.own_mode() else None
    except Exception:
        return None


def _closest_drag():
    """True when a drag is Trim to closest's extend (the page is in Trim to closest, option on)."""
    page = PAGE
    try:
        return page is not None and page.mode() == "Trim to closest" and closest_drag_extends()
    except Exception:
        return False


def _same_pick(tool, geo):
    sk = tool.sketch
    return (0 <= geo < sk.GeometryCount
            and sk.getGeometryId(geo) == getattr(tool, "_press_id", None))


class TrimTool(SketchTool):
    def __init__(self, gdoc, sketch):
        super().__init__(gdoc, sketch)
        self.reset()

    def icon_name(self):
        return "Sketcher_Pointer_Trimming"

    def title(self):
        return "Trim Entities"

    def starts_click_drag(self):
        return False

    def reset(self):
        super().reset()
        self.hover = None
        self.at = None           # where the hovered curve is taken
        self.last_trim = None
        self.trail = []          # Power trim: the path of the held pointer (SolidWorks draws it grey)
        self.power_trims = []    # (geo, point) trimmed along the path, for tests
        self.power_extends = []  # (geo, target, point) extended along the path with Shift, for tests
        self.extended = set()    # entities (Tag) extended in the stroke being drawn

    def _filter(self, obj, event):
        # the mouse moves pass through, so FreeCAD preselects the curve under the pointer (the
        # pick comes from it, as the C++ handler's getPreselectCurve); the markers follow right after
        if (obj is self.viewport or obj is self.quarter) and event.type() == QtCore.QEvent.MouseMove \
                and self._press is None:
            if self._other_down or other_buttons(event):
                return False
            QtCore.QTimer.singleShot(0, self._move)
            return False
        # On a fast stroke the live cursor can already be at the release
        # position by the time Qt delivers the press. Use the position of
        # each queued event. Ordinary hover still follows preselection.
        t = event.type()
        if (obj is self.viewport or obj is self.quarter) and t in (
                QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseButtonDblClick,
                QtCore.QEvent.MouseMove, QtCore.QEvent.MouseButtonRelease):
            previous = getattr(self, "_stroke_pos", None)
            self._stroke_pos = self._global(event)
            try:
                if (t == QtCore.QEvent.MouseButtonRelease and event.button() == QtCore.Qt.LeftButton
                        and self._press is not None and not self._other_down):
                    # Windows can coalesce the last move or omit it entirely.
                    delta = (self._stroke_pos - self._press[0]).manhattanLength()
                    if (self._dragged or delta >= QtWidgets.QApplication.startDragDistance()) and (
                            self._stroke_pos != getattr(self, "_last_move", None)):
                        self._dragged = True
                        self._move()
                elif t == QtCore.QEvent.MouseMove:
                    self._last_move = self._stroke_pos
                else:
                    self._last_move = None
                return super()._filter(obj, event)
            finally:
                self._stroke_pos = previous
        return super()._filter(obj, event)

    def pointer(self):
        pos = getattr(self, "_stroke_pos", None)
        if pos is None:
            return super().pointer()
        local = self.viewport.mapFromGlobal(pos)
        x = round(local.x() * self.ratio)
        y = round((self.viewport.height() - 1 - local.y()) * self.ratio)
        return self.plane_point(x, y), self.pixel_size(x, y)

    def on_move(self, p, px):
        d = self.snap(p, px, allow_point=False, allow_edge=False, allow_angle=False, allow_grid=False)
        if self._press is not None and self._dragged and _closest_drag():
            self.hover = None
            self.preview([], construction=self._closest_preview(d.position))
            return []
        if self._press is not None and self._dragged and _page_mode() is None:
            # SolidWorks' Power trim: hold the button and drag across the entities to trim them
            self._power_trim(d.position)
            self.hover = None
            self.preview([], construction=[list(self.trail)] if len(self.trail) > 1 else [])
            return []
        if self.trail and self._press is None:
            self.trail = []
        geo = hovered_edge(self.sketch, d.position, px, lambda at, curve: trimmable(self.sketch, at))
        # Use a single snapshot for hit validation and marker calculation.
        geometry = self.sketch.Geometry if geo is not None and 0 <= geo < self.sketch.GeometryCount else None
        self.hover = geo if trimmable(self.sketch, geo, geometry) else None
        if self.hover is not None and not near_curve(geometry[geo], d.position, 8.0 * px):
            self.hover = None   # a stale preselection (the pointer is not on that curve)
        self.at = inside(geometry[geo], d.position, px) if self.hover is not None else None
        marks = trim_points(self.sketch, self.hover, d.position, geometry) if self.hover is not None else None
        self.preview([], points=marks or [])
        return []

    def _power_trim(self, pos):
        """Trims each entity the path from the last pointer position to pos crosses, at the crossing,
        nearest first (each its own Trim edge step, as SolidWorks trims them while the pointer goes)."""
        if not self.trail:
            self.trail = [pos]
            return
        start = self.trail[-1]
        if len(self.trail) == 1 and length(sub(pos, start)) > EPS:
            # the first stroke piece starts a few pixels behind the press, so a curve the press was
            # on (or just short of) is crossed too
            back = unit_from(pos, start)
            reach = 4.0 * (self.pixel or 0.1)
            start = (start[0] + back[0] * reach, start[1] + back[1] * reach)
        self.trail.append(pos)
        sk = self.sketch
        extending = shift_extends() and shift_held()
        for _ in range(16):
            if length(sub(pos, start)) < EPS:
                return
            path = Part.LineSegment(V(start), V(pos))
            best = None
            # Accessing sk.Geometry copies the entire sketch. Read each list
            # once per scan and refresh both after each trim or extension.
            facades = getattr(sk, "GeometryFacadeList", None)
            ignore = ignore_construction()
            for geo, g in enumerate(sk.Geometry):
                if not _can_trim(sk, geo, g, facades, ignore):
                    continue
                if extending and (g.TypeId not in KEEPABLE[:2] or g.Tag in self.extended):
                    continue
                try:
                    hits = path.intersect(g)
                except Exception:
                    continue
                for h in hits:
                    q = (h.X, h.Y) if hasattr(h, "X") else (h.x, h.y)
                    t = length(sub(q, start))
                    if t > EPS * 10 and (best is None or t < best[0]):
                        best = (t, geo, q)
            if best is None:
                return
            _, geo, q = best
            self.hover = geo
            if extending:
                self._extend(geo, q)
            else:
                self._trim(geo, q, ask=False)
                self.power_trims.append((geo, q))
            # go on from just past the crossing
            step = unit_from(start, pos)
            start = (q[0] + step[0] * 1e-4, q[1] + step[1] * 1e-4)

    def _closest_preview(self, pos):
        """Trim to closest drag: the extension the release will make, shown from the pressed entity's
        end nearest the pointer (as Extend Entities shows it)."""
        from . import extend as E
        geo = getattr(self, "_press_pick", (None, None))[0]
        sk = self.sketch
        if geo is None or not _same_pick(self, geo):
            return []
        geometry = sk.Geometry
        if geometry[geo].TypeId not in KEEPABLE[:2]:
            return []
        try:
            ext = E.extension(sk, geo, pos, geometry)
            return [E._preview_points(sk, geo, ext, geometry)] if ext is not None else []
        except Exception as _fw_err:
            _fw_log("fwsketch/trim.py:closest-preview", _fw_err)
            return []

    def _closest_extend(self, geo, pos):
        """Trim to closest drag released: geo grows at its end nearest pos to the closest entity."""
        from . import extend as E
        sk = self.sketch
        if not (0 <= geo < sk.GeometryCount) or sk.Geometry[geo].TypeId not in KEEPABLE[:2]:
            return
        if E.extension(sk, geo, pos) is None:
            return              # nothing ahead of that end: no empty undo step
        try:
            done = self.transaction("Extend edge", lambda: E.extend_end(sk, geo, pos))
        except Exception as e:
            App.Console.PrintError("FreeCAD Extend: %s\n" % e)
            TB.tell(str(e))
            return
        if done is not None:
            self.power_extends.append((geo, done[0], done[1]))

    def _extend(self, geo, q):
        """Shift + Power trim: the crossed line or arc grows at its end nearest the crossing."""
        from . import extend as E
        sk = self.sketch
        self.extended.add(sk.Geometry[geo].Tag)
        try:
            Gui.Selection.clearPreselection()
        except Exception as _fw_err:
            _fw_log("fwsketch/trim.py:extend-presel", _fw_err)
        if E.extension(sk, geo, q) is None:
            return              # nothing ahead of that end: no empty undo step
        try:
            done = self.transaction("Extend edge", lambda: E.extend_end(sk, geo, q))
        except Exception as e:
            App.Console.PrintError("FreeCAD Extend: %s\n" % e)
            TB.tell(str(e))
            return
        if done is not None:
            self.power_extends.append((geo, done[0], done[1]))

    def _left_press(self, event):
        # SolidWorks: the press only starts the gesture. A release without a drag trims the piece
        # that was under the pointer; a drag is Power trim from the press point on, so a stroke
        # that starts on (or right before) a curve trims it too (tester, Beginners 1: two strokes
        # across a fillet arc did nothing, the press had trimmed or asked first)
        self._press = (self._global(event), False)
        self._dragged = False
        self._move()
        d = self.decision
        self._press_pick = (self.hover, self.at if d is not None and self.hover is not None else None)
        self._press_id = self.sketch.getGeometryId(self.hover) if self.hover is not None else None
        self.trail = [d.position] if d is not None else []
        self.extended = set()

    def _left_release(self):
        press, self._press = self._press, None
        pick, self._press_pick = getattr(self, "_press_pick", (None, None)), (None, None)
        dragged, self._dragged = self._dragged, False
        if press is None or TB._active is not self:
            return
        # A deletion or undo can move a different curve into the same
        # slot between press and release. Never trim that replacement.
        if pick[0] is not None and not _same_pick(self, pick[0]):
            pick = (None, None)
        page = _page_mode()
        if dragged and pick[0] is not None and _closest_drag():
            d = self.decision
            if d is not None:
                self._closest_extend(pick[0], d.position)
        elif page is not None:
            if not dragged and pick[0] is not None and pick[1] is not None:
                try:
                    page.own_pick(pick[0], pick[1])
                except Exception as error:
                    App.Console.PrintWarning("FreeCAD: trim: %s\n" % error)
        elif not dragged and pick[0] is not None and pick[1] is not None:
            self._trim(pick[0], pick[1])
        self.trail = []
        self.preview([])
        if TB._active is self:
            self._move()

    def on_click(self, d):
        if self.hover is None or _page_mode() is not None:
            return
        self._trim(self.hover, self.at)

    def _trim(self, geo, pointer, ask=True):
        sk = self.sketch
        keep = keep_as_construction() and not is_construction(sk, geo)
        if ask and loses_relation(sk, geo):
            App.Console.PrintLog("FreeCAD Trim: Edge%d carries a midpoint or Equal relation, asking\n" % (geo + 1))
            if not confirm_relation_loss():
                self.last_trim = (geo, pointer, "declined")
                return

        def body():
            before = sk.Geometry[geo].copy()
            # other geometry already on the same curve stays out of the reckoning
            others = {curve_key(g) for i, g in enumerate(sk.Geometry) if i != geo and same_curve(before, g)}
            touching = _tangent_ends(sk, geo)
            from .. import onedge, trimmodes as TM
            converted = onedge.read(sk)
            on_line = TM.others_on_line(sk, geo)
            TM.trim_native(sk, geo, V(pointer), before)
            # a midpoint or other relation the trim could not carry over can be left malformed
            # (tester EX505: "Remove the following malformed constraint: 13"): SolidWorks deletes the
            # relation with the trim, as its question says
            try:
                sk.solve()
                bad = sorted(set(sk.MalformedConstraints), reverse=True)
            except Exception:
                bad = []
            for i in bad:
                try:
                    sk.delConstraint(i - 1)
                except Exception as _fw_err:
                    _fw_log("fwsketch/trim.py:495", _fw_err)
            _keep_tangent(sk, touching, before)
            coradial(sk, before, geo, others)
            TM.keep_collinear(sk, before, on_line)     # line pieces stay Collinear (FwTrimKeepCollinear)
            onedge.give_back(sk, converted)
            drop_redundant(sk)
            added = []
            if keep and before.TypeId in KEEPABLE:
                remaining = [g for g in sk.Geometry if same_curve(before, g) and curve_key(g) not in others]
                for piece in removed_pieces(before, remaining):
                    added.append(sk.addGeometry(piece, True))
            return added

        try:
            Gui.Selection.clearPreselection()
        except Exception as _fw_err:
            _fw_log("fwsketch/trim.py:506", _fw_err)
        try:
            added = self.transaction("Trim edge", body)
        except Exception as e:
            App.Console.PrintError("FreeCAD Trim: %s\n" % e)
            TB.tell("This entity could not be trimmed here.")
            added = []
        self.last_trim = (geo, pointer, added)
        self.hover = None
        self.preview([])


def _tangent_ends(sk, geo):
    """Tags of (entity, end) held tangent on geo (end to edge) before a trim of geo."""
    out = []
    try:
        tags = [g.Tag for g in sk.Geometry]
        for c in sk.Constraints:
            if c.Type != "Tangent":
                continue
            for a, ap, b, bp in ((c.First, c.FirstPos, c.Second, c.SecondPos),
                                 (c.Second, c.SecondPos, c.First, c.FirstPos)):
                if b == geo and int(bp) == 0 and int(ap) in (1, 2) and 0 <= a < len(tags):
                    out.append((tags[a], int(ap)))
    except Exception as _fw_err:
        _fw_log("fwsketch/trim.py: tangent ends", _fw_err)
    return out


def _keep_tangent(sk, touching, before):
    """SolidWorks keeps an entity tangent at its end to what is left of a trimmed curve. FreeCAD's
    trim can turn such an end into a plain Coincident with a new piece's end (the line can then
    swing), or drop it when a circle becomes an arc. A Coincident becomes an end to end Tangent
    again; a dropped one is put back end to edge on the piece the end lies on."""
    if not touching:
        return
    try:
        import Sketcher
        for tag, pos in touching:
            tags = [g.Tag for g in sk.Geometry]
            if tag not in tags:
                continue
            a = tags.index(tag)
            pieces = [i for i, g in enumerate(sk.Geometry) if g.TypeId in ROUND and same_curve(before, g)]
            done = False
            for k, c in enumerate(sk.Constraints):
                if (c.First, int(c.FirstPos)) == (a, pos):
                    b, bp = c.Second, int(c.SecondPos)
                elif (c.Second, int(c.SecondPos)) == (a, pos):
                    b, bp = c.First, int(c.FirstPos)
                else:
                    continue
                if b not in pieces:
                    continue
                if c.Type == "Coincident" and bp in (1, 2):
                    sk.delConstraint(k)
                    sk.addConstraint(Sketcher.Constraint("Tangent", a, pos, b, bp))
                done = True             # held on the curve still (tangent or not, as FreeCAD carried it)
                break
            if done:
                continue
            end = sk.getPoint(a, pos)
            for b in pieces:
                if sk.Geometry[b].toShape().distToShape(Part.Vertex(end))[0] < 1e-6:
                    sk.addConstraint(Sketcher.Constraint("Tangent", a, pos, b))
                    break
    except Exception as _fw_err:
        _fw_log("fwsketch/trim.py: keep tangent", _fw_err)


ROUND = ("Part::GeomCircle", "Part::GeomArcOfCircle")
SIZED = ("Radius", "Diameter", "Equal")


def coradial(sk, before, geo, others):
    """A circle or arc trimmed into pieces: SolidWorks keeps them Coradial (same centre, same
    radius), so the one radius dimension still sizes them all. FreeCAD's trim joins the centres
    only; an Equal from the trimmed piece to each new one adds the same radius (fix226)."""
    if before.TypeId not in ROUND:
        return []
    try:
        geos = sk.Geometry
        pieces = [i for i, g in enumerate(geos) if same_curve(before, g) and curve_key(g) not in others
                  and not sk.getConstruction(i)]
        if len(pieces) < 2:
            return []
        base = geo if geo in pieces else pieces[0]

        def sized(i):
            return any(c.Type in SIZED and (c.First == i or (c.Type == "Equal" and c.Second == i))
                       for c in sk.Constraints)
        out = []
        import Sketcher
        for i in pieces:
            if i == base or sized(i):
                continue
            before = set(holdstill._spare(sk))
            k = sk.addConstraint(Sketcher.Constraint("Equal", base, i))
            sk.solve()
            if set(holdstill._spare(sk)) - before:      # FreeCAD can name an older relation of the group
                sk.delConstraint(k)         # already held the same size: nothing to add
                continue
            out.append(k)
        return out
    except Exception as _fw_err:
        _fw_log("fwsketch/trim.py: coradial", _fw_err)
        return []


def drop_redundant(sk, limit=8):
    """fix272: FreeCAD's trim adds an end relation (or carries one) that other relations already hold:
    the sketch turned Invalid ("redundant constraints") and the feature kept the old shape. SolidWorks
    never leaves a trimmed sketch broken: the relation the solver names redundant goes, one at a time."""
    try:
        for _ in range(limit):
            sk.solve()
            red = sorted(set(sk.RedundantConstraints), reverse=True)
            if not red:
                return
            sk.delConstraint(red[0] - 1)
    except Exception as _fw_err:
        _fw_log("fwsketch/trim.py: drop redundant", _fw_err)


def unit_from(a, b):
    d = sub(b, a)
    n = length(d)
    return (d[0] / n, d[1] / n) if n > 0 else (0.0, 0.0)


def start_trim():
    gdoc, sketch = edited_sketch()
    t = TrimTool(gdoc, sketch)
    t.begin()
    return t
