# SPDX-License-Identifier: LGPL-2.1-or-later
"""Split Entities on stock FreeCAD, as SolidWorks does it: move the pointer over an entity and the
split point shows on it; a click splits it there into two entities joined end to end. A closed
entity (circle, ellipse, closed spline) takes two split points: the first click leaves a split
point on it, the second makes two pieces between them. The tool stays for the next split until
Esc or Select. FreeCAD's own Split splits a circle at one point, into one arc."""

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
from PySide import QtCore

from .toolbase import SketchTool, edited_sketch, other_buttons
from . import toolbase
from . import trim as T

GENERAL = "User parameter:BaseApp/Preferences/Mod/Sketcher/General"
CLOSED = ("Part::GeomCircle", "Part::GeomEllipse")
SPLITTABLE = ("Part::GeomLineSegment", "Part::GeomArcOfCircle", "Part::GeomArcOfEllipse",
              "Part::GeomArcOfHyperbola", "Part::GeomArcOfParabola", "Part::GeomBSplineCurve") + CLOSED


def on_curve(geo, p):
    """The point of geo nearest p (sketch x, y)."""
    try:
        u = geo.parameter(App.Vector(p[0], p[1], 0))
        q = geo.value(u)
        return (q.x, q.y)
    except Exception as _fw_err:
        _fw_log("fwsketch/split.py:44", _fw_err)
        return None


def _split_position(curve, pointer):
    at = on_curve(curve, pointer)
    if at is None or not all(math.isfinite(v) for v in at):
        return None
    if not is_closed(curve):
        for end in (curve.StartPoint, curve.EndPoint):
            if math.hypot(at[0] - end.x, at[1] - end.y) <= 1e-6:
                return None
    return at


def is_closed(geo):
    if geo.TypeId in CLOSED:
        return True
    if geo.TypeId == "Part::GeomBSplineCurve":
        try:
            return bool(geo.isClosed()) or bool(geo.isPeriodic())
        except Exception as _fw_err:
            _fw_log("fwsketch/split.py:55", _fw_err)
            return False
    return False


def line_safe_on():
    """A line is split by FreeWorks' own cut (jogline.cut) instead of SketchObject.split, which crashes FreeCAD
    1.1 on a line that has an Angle (SketchObject::deriveConstraintsForPieces). On by default (splitpton050):
    Sketcher/General FwSplitLineSafe."""
    try:
        return App.ParamGet(GENERAL).GetBool("FwSplitLineSafe", True)
    except Exception:
        return False


def split_line(sketch, geo, at):
    """Keep dimensions on the original line and join the pieces collinearly.

    Endpoint Tangent on two lines is the sketcher's joined Collinear relation.
    The far endpoint and overall length are transferred by jogline.cut.
    """
    from .. import onedge
    held = onedge.read(sketch)
    import Sketcher as _S
    from .. import jogline
    g = sketch.Geometry[geo]
    d = g.EndPoint - g.StartPoint
    distance = (App.Vector(at[0], at[1], 0) - g.StartPoint).dot(d) / max(d.Length, 1e-9)
    if not 1e-6 < distance < d.Length - 1e-6:
        raise ValueError("Choose a point inside the line.")
    q = g.StartPoint + d * (distance / d.Length)
    last = jogline.cut(sketch, geo, q, q)
    edge = held.get(sketch.getGeometryId(geo), (None,))[0]
    count, tied = sketch.ConstraintCount, None
    if edge is not None:
        # on a model edge the solver lost its way with the angle of a short piece when the part changed: the point is
        # held to the edge itself
        sketch.addConstraint([_S.Constraint("Coincident", geo, 2, last, 1), _S.Constraint("PointOnObject", geo, 2, edge)])
        tied = sketch.solve()
        if tied != 0:       # beside a chamfer the corner point already holds the piece to the edge: once is enough
            sketch.delConstraints(list(range(count, sketch.ConstraintCount)))
    if tied != 0:
        sketch.addConstraint([_S.Constraint("Tangent", geo, 2, last, 1)])     # as a list: solved below, once
    if sketch.solve() != 0:
        raise ValueError("Could not split this line with its existing relations.")
    return last


def split(sketch, geo, at):
    """Splits geo at sketch point at; returns the id of the second piece."""
    if line_safe_on() and sketch.Geometry[geo].TypeId == "Part::GeomLineSegment":
        return split_line(sketch, geo, at)
    else:
        from .. import touchkeep, trimmodes
        touching, number = touchkeep.read(sketch), sketch.getGeometryId(geo)
        new = trimmodes.split_at(sketch, geo, App.Vector(at[0], at[1], 0))
    sketch.solve()
    if new is not None:
        touchkeep.give_back(sketch, touching, {number: [new]})
    return new


def split_closed(sketch, geo, first, second):
    """A closed entity split at two points: two pieces end to end."""
    if closed_tie_on() and sketch.Geometry[geo].TypeId == "Part::GeomCircle":
        return _split_circle(sketch, geo, first, second)
    from .. import trimmodes
    last = sketch.getGeometryId(geo)
    trimmodes.split_at(sketch, geo, App.Vector(first[0], first[1], 0))      # the closed curve opens there
    sketch.solve()
    piece = next(i for i in range(sketch.GeometryCount) if sketch.getGeometryId(i) == last)
    other = trimmodes.split_at(sketch, piece, App.Vector(second[0], second[1], 0))
    sketch.solve()
    if closed_tie_on():
        piece = next(i for i in range(sketch.GeometryCount) if sketch.getGeometryId(i) == last)
        if other is None or sketch.Geometry[piece].TypeId != "Part::GeomArcOfEllipse":
            tie_open_point(sketch, first)
        else:
            _tie_ellipse(sketch, piece, other, first)


def _tie_ellipse(sketch, a, b, at):
    """The two pieces a, b of an ellipse, joined at the second split point, stay one ellipse and joined at the first
    one, at, too. Equal radii and both joints are one equation too many (the sketch turned over-defined): the first
    joint is Coincident, the second Tangent, and together with the shared center they hold the shape."""
    equal = [i for i, c in enumerate(sketch.Constraints) if c.Type == "Equal" and {c.First, c.Second} == {a, b}]
    joints = [i for i, c in enumerate(sketch.Constraints) if c.Type == "Coincident" and {c.First, c.Second} == {a, b}
              and {int(c.FirstPos), int(c.SecondPos)} == {1, 2}]
    if len(equal) != 1 or len(joints) != 1:
        return
    removed = [sketch.Constraints[i] for i in sorted(equal + joints)]
    joint = sketch.Constraints[joints[0]]
    count = sketch.ConstraintCount
    for i in sorted(equal + joints, reverse=True):
        sketch.delConstraint(i)
    sketch.addConstraint(Sketcher.Constraint("Tangent", joint.First, joint.FirstPos, joint.Second, joint.SecondPos))
    if tie_open_point(sketch, at) is not None and sketch.solve() == 0 and not sketch.RedundantConstraints:
        return
    # split points straight across the center: they say nothing more about the shape, Equal has to
    for i in range(sketch.ConstraintCount - 1, count - 3, -1):
        sketch.delConstraint(i)
    sketch.addConstraint(removed)
    sketch.solve()


def _split_circle(sketch, geo, first, second):
    """Replace the original circle in place, appending its complementary arc.

    The native double split drops diameter expressions and construction state
    on 26.3. Keep existing constraint indices and the original geometry's ID.
    An endpoint tangent plus a coincident opposite endpoint keeps the arcs
    coradial without duplicating the radius equation.
    """
    from .. import geomkeep
    geos = geomkeep.read(sketch)
    circle = geos[geo]
    construction = sketch.getConstruction(geo)
    expressions = dict(sketch.ExpressionEngine)
    u, v = sorted(circle.parameter(App.Vector(*p, 0)) % math.tau for p in (first, second))
    if min(v - u, math.tau - v + u) * circle.Radius < 1e-6:
        raise ValueError("Choose two different points on the circle.")
    geos[geo] = geomkeep.like(circle, Part.ArcOfCircle(circle, u, v))
    sketch.Geometry = geos
    other = sketch.addGeometry(Part.ArcOfCircle(circle, v, u + math.tau), construction)
    sketch.addConstraint([Sketcher.Constraint("Coincident", geo, 2, other, 1),
                          Sketcher.Constraint("Tangent", geo, 1, other, 2)])
    if (sketch.solve() != 0 or dict(sketch.ExpressionEngine) != expressions
            or any(sketch.getConstruction(i) != construction for i in (geo, other))):
        raise ValueError("Could not split this circle with its existing relations.")


def closed_tie_on():
    """A closed entity split at two points: its two pieces are joined at both split points, as
    SOLIDWORKS' two split points hold them; FreeCAD's split opens the curve at the first point and leaves
    the pieces free there. On by default (splitpton050): Sketcher/General FwSplitClosedTie."""
    try:
        return App.ParamGet(GENERAL).GetBool("FwSplitClosedTie", True)
    except Exception:
        return False


def tie_open_point(sketch, at):
    """Coincident between the two piece ends at point at, when nothing ties them yet."""
    from . import unseen
    p = App.Vector(at[0], at[1], 0)
    ends, skip = [], unseen.ids(sketch)
    for h, g in enumerate(sketch.Geometry):
        if h in skip or not hasattr(g, "StartPoint") or g.TypeId == "Part::GeomPoint":
            continue
        for q in (1, 2):
            if (sketch.getPoint(h, q) - p).Length < 1e-6:
                ends.append((h, q))
    if len(ends) != 2:
        return None
    (a, ap), (b, bp) = ends
    if any(c.Type == "Coincident" and {(c.First, int(c.FirstPos)), (c.Second, int(c.SecondPos))} == {(a, ap), (b, bp)}
           for c in sketch.Constraints):
        return None
    return sketch.addConstraint(Sketcher.Constraint("Coincident", a, ap, b, bp))


class SplitTool(SketchTool):
    def __init__(self, gdoc, sketch):
        super().__init__(gdoc, sketch)
        self.reset()

    def icon_name(self):
        return "Sketcher_Pointer_Splitting"

    def title(self):
        return "Split Entities"

    def starts_click_drag(self):
        return False

    def reset(self):
        super().reset()
        self.hover = None
        self.at = None
        self.pending = None      # (geo, point) in the preview only, never a real sketch point
        self.last = None         # for tests

    def _filter(self, obj, event):
        if (obj is self.viewport or obj is self.quarter) and event.type() == QtCore.QEvent.MouseMove \
                and self._press is None:
            if self._other_down or other_buttons(event):
                return False
            QtCore.QTimer.singleShot(0, self._move)
            return False
        return super()._filter(obj, event)

    def on_move(self, p, px):
        d = self.snap(p, px, allow_point=False, allow_edge=False, allow_angle=False, allow_grid=False)
        sk = self.sketch
        geo = T.hovered_edge(sk, d.position, px, lambda _geo, curve: curve.TypeId in SPLITTABLE)
        pending = getattr(self, "pending", None)
        if pending and (pending[0] >= sk.GeometryCount
                        or sk.getGeometryId(pending[0]) != self._pending_id):
            self.pending = None
        # Geometry copies the entire list. Resolve the hovered curve once.
        curve = sk.Geometry[geo] if geo is not None and 0 <= geo < sk.GeometryCount else None
        ok = (curve is not None and curve.TypeId in SPLITTABLE
              and T.near_curve(curve, d.position, 8.0 * px))
        self.at = _split_position(curve, d.position) if ok else None
        self.hover = geo if self.at is not None else None
        self._hover_id = sk.getGeometryId(geo) if self.hover is not None else None
        self._draw_points()
        return []

    def _draw_points(self):
        points = [self.pending[1]] if self.pending else []
        if self.at is not None:
            points.append(self.at)
        self.preview([], points=points)

    def end(self):
        self.pending = None
        super().end()

    def on_click(self, d):
        if self.hover is None or self.at is None:
            geo = T.hovered_edge(self.sketch, d.position, self.pixel)
            if toolbase.preselected_subs(self.sketch) and not (geo is not None and 0 <= geo < self.sketch.GeometryCount
                                        and self.sketch.Geometry[geo].TypeId in SPLITTABLE):
                toolbase.tell("This entity cannot be split.")
            return
        geo, at = self.hover, self.at
        sk = self.sketch
        try:
            Gui.Selection.clearPreselection()
        except Exception as _fw_err:
            _fw_log("fwsketch/split.py:152", _fw_err)
        try:
            if geo >= sk.GeometryCount:
                self.pending = self.hover = self.at = None
                self._draw_points()
                return
            identity = sk.getGeometryId(geo)
            curve = sk.Geometry[geo]
            # A delete, undo or solve can replace the curve under the
            # same index between moves or between the two clicks.
            if (getattr(self, "_hover_id", identity) not in (None, identity)
                    or not T.near_curve(curve, at, 1e-6)):
                self.pending = self.hover = self.at = None
                self._draw_points()
                return
            if is_closed(curve):
                if (self.pending is None or self.pending[0] != geo
                        or self._pending_id != identity
                        or not T.near_curve(curve, self.pending[1], 1e-6)):
                    self.pending = (geo, at)
                    self._pending_id = identity
                    self.last = ("point", geo, at)
                else:
                    first = self.pending[1]
                    if math.dist(first, at) < 1e-6:
                        return
                    self.transaction("Split Entities", lambda: split_closed(sk, geo, first, at))
                    self.pending = None
                    self.last = ("closed", geo, at)
            else:
                self.pending = None
                self.transaction("Split Entities", lambda: split(sk, geo, at))
                self.last = ("open", geo, at)
        except Exception as e:
            App.Console.PrintError("FreeCAD Split: %s\n" % e)
            toolbase.tell("This entity could not be split here.")
        self.hover = self.at = None
        self._draw_points()


# --------------------------------------------------------------------------- deleting a split point


def delete_joins_on():
    """Delete on a split point combines the two entities it joins back into one, as SOLIDWORKS does
    (Combining Split Entities). On by default: Sketcher/General FwSplitPointDeleteJoins; off, Delete on
    the point takes its relations away, as FreeCAD does."""
    try:
        return App.ParamGet(GENERAL).GetBool("FwSplitPointDeleteJoins", False)
    except Exception:
        return False


def circle_joins_on():
    """Respect an explicit prior opt-out until the circle setting is changed."""
    p = App.ParamGet(GENERAL)
    return p.GetBool("FwSplitCircleDeleteJoins", p.GetBool("FwSplitPointDeleteJoins", True))


def _complete_circle(a, b):
    return (a.TypeId == b.TypeId == "Part::GeomArcOfCircle" and T.same_curve(a, b)
            and (a.StartPoint - b.EndPoint).Length < 1e-6
            and (a.EndPoint - b.StartPoint).Length < 1e-6
            and abs(a.LastParameter - a.FirstParameter + b.LastParameter - b.FirstParameter - math.tau) < 1e-7)


def _rejoin_circle(sketch, first, second):
    """Keep the original arc's ID, whole-circle dimensions and center references.

    Only discard the two internal joins. An extra dependency on an endpoint
    or the appended arc needs an explicit decision by the sketch author.
    """
    from .. import geomkeep
    a, b = sorted((first, second))
    geos = geomkeep.read(sketch)
    arc = geos[a]
    if not _complete_circle(arc, geos[b]) or sketch.getConstruction(a) != sketch.getConstruction(b):
        raise ValueError("The arcs do not form a single circle.")
    joins = {}
    count = sketch.ConstraintCount
    removed = []
    for index, c in enumerate(sketch.Constraints):
        refs = [(c.First, int(c.FirstPos)), (c.Second, int(c.SecondPos)), (c.Third, int(c.ThirdPos))]
        if (c.Type in ("Coincident", "Tangent") and {c.First, c.Second} == {a, b}
                and {c.FirstPos, c.SecondPos} == {1, 2} and c.Third == -2000 and getattr(c, "IsActive", True)):
            joins[dict(refs)[a]] = c.Type
            removed.append(index)
        elif any(g == b or (g == a and pos in (1, 2)) for g, pos in refs):
            raise ValueError("Remove the extra relations on the split points or second arc first.")
    if set(joins.values()) != {"Coincident", "Tangent"}:
        raise ValueError("The arcs no longer have both split relations.")
    # Native deletion shifts constraints after the two internal joins.
    # Validate indexed expressions at the surviving dimension's new index.
    import re
    expressions = {}
    for path, text in sketch.ExpressionEngine:
        match = re.fullmatch(r"(\.?Constraints)\[(\d+)\]", path)
        if match:
            old = int(match[2])
            path = "%s[%d]" % (match[1], old - sum(i < old for i in removed))
        expressions[path] = text
    construction = sketch.getConstruction(a)
    circle = geomkeep.like(arc, Part.Circle(arc.Center, arc.Axis, arc.Radius))
    sketch.delGeometry(b)
    # Re-read after native deletion so subsequent geometry keeps its updated IDs.
    geos = geomkeep.read(sketch)
    geos[a] = circle
    sketch.Geometry = geos
    if (sketch.solve() != 0 or sketch.ConstraintCount != count - 2
            or sketch.getConstruction(a) != construction or sketch.Geometry[a].TypeId != "Part::GeomCircle"
            or not T.same_curve(arc, sketch.Geometry[a]) or expressions != dict(sketch.ExpressionEngine)):
        raise ValueError("Could not restore the circle and keep the other relations.")
    return a


def split_point(sketch, vertex):
    """((a, a_end), (b, b_end)) for sketch vertex index vertex (0-based) when it is a split point: exactly two
    entities end there, end to end with a Coincident, on the same line or the same circle (arcs running on,
    the end of one at the start of the other), both solid or both construction. Else None."""
    try:
        g, pos = sketch.getGeoVertexIndex(vertex)
    except Exception:
        return None
    pos = int(pos)
    if g < 0 or pos not in (1, 2):
        return None
    at = sketch.getPoint(g, pos)
    ends = []
    for h, x in enumerate(sketch.Geometry):
        if x.TypeId not in ("Part::GeomLineSegment", "Part::GeomArcOfCircle"):
            if hasattr(x, "StartPoint") and any((sketch.getPoint(h, q) - at).Length < 1e-6 for q in (1, 2)):
                return None             # something else ends there too
            continue
        for q in (1, 2):
            if (h, q) != (g, pos) and (sketch.getPoint(h, q) - at).Length < 1e-6:
                ends.append((h, q))
    if len(ends) != 1:
        return None
    h, hp = ends[0]
    if h == g:
        return None
    a, b = sketch.Geometry[g], sketch.Geometry[h]
    if a.TypeId not in ("Part::GeomLineSegment", "Part::GeomArcOfCircle") or not T.same_curve(a, b) \
            or bool(sketch.getConstruction(g)) != bool(sketch.getConstruction(h)):
        return None
    if a.TypeId == "Part::GeomArcOfCircle" and {pos, hp} != {1, 2}:
        return None
    joints = (("Coincident", "Tangent") if a.TypeId == "Part::GeomLineSegment" or _complete_circle(a, b)
              else ("Coincident",))
    tied = any(c.Type in joints and {(c.First, int(c.FirstPos)), (c.Second, int(c.SecondPos))} == {(g, pos), (h, hp)}
               for c in sketch.Constraints)
    return ((g, pos), (h, hp)) if tied else None


DROPPED_ON_EDGE = ("Distance", "DistanceX", "DistanceY")       # a length of one piece means nothing once joined


def join(sketch, a, a_end, b, b_end):
    """Makes a the whole of a and b and deletes b. b's far end and b's relations to other entities move to a;
    relations at the split point, between a and b, and lengths of a piece go."""
    from .. import geomkeep
    # Keep the original (lower) geometry ID in either selection order.
    # The other piece was appended by Split Entities.
    if a > b:
        a, a_end, b, b_end = b, b_end, a, a_end
    geometry = geomkeep.read(sketch)
    ga, gb = geometry[a], geometry[b]
    far = sketch.getPoint(b, 3 - b_end)
    if ga.TypeId == "Part::GeomLineSegment":
        whole = Part.LineSegment(far, ga.EndPoint) if a_end == 1 else Part.LineSegment(ga.StartPoint, far)
        new_far = a_end
    else:
        center = ga.Location if hasattr(ga, "Location") else ga.Center
        circle = Part.Circle(center, App.Vector(0, 0, 1), ga.Radius)
        # Sketcher endpoints run counterclockwise. The two original arcs
        # may have independent local axes and reversed OCC parameter order.
        start = far if a_end == 1 else sketch.getPoint(a, 1)
        angle = math.atan2(start.y - center.y, start.x - center.x)
        sweep = (ga.LastParameter - ga.FirstParameter) + (gb.LastParameter - gb.FirstParameter)
        whole = Part.ArcOfCircle(circle, angle, angle + sweep)
        new_far = a_end
    construction = bool(sketch.getConstruction(a))
    merged = a

    def ref(geo, pos):
        """(geo, pos) after the join, or None when the relation goes."""
        if geo == b:
            if pos == b_end:
                return None
            if pos == 3 - b_end:
                return merged, new_far
            return merged, pos  # the edge or the centre
        if geo == a and pos == a_end:
            return None
        return geo, pos  # delGeometry renumbers all subsequent references

    kept = []
    for c in sketch.Constraints:
        refs = [(c.First, int(c.FirstPos)), (c.Second, int(c.SecondPos)), (c.Third, int(c.ThirdPos))]
        used = [r for r in refs if r[0] is not None and r[0] >= 0]
        # A single arc's included angle describes the removed piece just
        # like its length. A line angle, however, still sets direction.
        piece_angle = c.Type == "Angle" and ga.TypeId == "Part::GeomArcOfCircle"
        if (c.Type in DROPPED_ON_EDGE or piece_angle) and used in ([(a, 0)], [(b, 0)]):
            continue
        new = []
        gone = False
        for i, (geo, pos) in enumerate(refs):
            if geo is None or geo == -2000 or (geo < 0 and geo != -2000):
                new.append((geo, pos))
                continue
            r = ref(geo, pos)
            if r is None:
                gone = True
                break
            new.append(r)
        if gone:
            continue
        if c.Type in ("Tangent", "Equal", "Parallel", "Perpendicular") and [n[0] for n in new[:2]] == [merged, merged]:
            continue            # between the two pieces: nothing once they are one (a Coincident between
            #                     their other ends, a split circle's other split point, stays)
        c.First, c.FirstPos = new[0][0], new[0][1]
        if c.Second is not None and c.Second != -2000:
            c.Second, c.SecondPos = new[1][0], new[1][1]
        if c.Third is not None and c.Third != -2000:
            c.Third, c.ThirdPos = new[2][0], new[2][1]
        kept.append(c)
    seen, unique = set(), []
    for c in kept:              # the same relation from both pieces (an Angle each) is one now
        key = (c.Type, c.First, int(c.FirstPos), c.Second, int(c.SecondPos), c.Third, int(c.ThirdPos), round(c.Value, 9))
        if key in seen:
            continue
        seen.add(key)
        unique.append(c)
    kept = unique
    # Keep native constraint identities so named and indexed equations
    # follow surviving dimensions. Do not clear and recreate the list.
    geometry[a] = geomkeep.like(ga, whole)
    sketch.Constraints = kept
    sketch.Geometry = geometry
    sketch.delGeometry(b)
    if construction:
        sketch.setConstruction(merged, True)
    # copies of one relation on both pieces (Horizontal on each) are one relation too many now
    for _ in range(8):
        sketch.solve()
        red = sorted(set(sketch.RedundantConstraints), reverse=True)
        if not red:
            break
        sketch.delConstraint(red[0] - 1)
    return merged


def delete_split_point(sketch):
    """Delete a single split point in the edited sketch in one undo step."""
    general = delete_joins_on()
    circles = circle_joins_on()
    if not general and not circles:
        return False
    picks = []
    for sel in Gui.Selection.getSelectionEx():
        if sel.Object is not sketch or not sel.SubElementNames:
            return False
        for sub in sel.SubElementNames:
            picks.append(sub.split(".")[-1])
    if len(picks) != 1 or not picks[0].startswith("Vertex") or not picks[0][6:].isdigit():
        return False
    found = split_point(sketch, int(picks[0][6:]) - 1)
    if found is None:
        return False
    (a, a_end), (b, b_end) = found
    circle = _complete_circle(sketch.Geometry[a], sketch.Geometry[b])
    if not (circles if circle else general):
        return False
    doc = sketch.Document
    doc.openTransaction("Delete")
    try:
        if circle:
            _rejoin_circle(sketch, a, b)
        else:
            join(sketch, a, a_end, b, b_end)
    except Exception as error:
        doc.abortTransaction()
        if not circle:
            raise
        Gui.getMainWindow().statusBar().showMessage(str(error), 5500)
        return True  # keep the selection and do not fall through to another Delete
    doc.commitTransaction()
    Gui.Selection.clearSelection()
    doc.recompute()
    return True


class DeleteWatch(QtCore.QObject):
    """The Delete key in the 3D view while a sketch is edited: FreeCAD deletes the sketch's picks as the key's
    shortcut is looked up (before the key press itself), so a split point picked alone is combined here first,
    at that look-up (ShortcutOverride), and the shortcut is not run."""

    def __init__(self):
        super().__init__()
        from . import appevents
        appevents.listen(self, (QtCore.QEvent.ShortcutOverride, QtCore.QEvent.KeyPress))

    def stop(self):
        try:
            from . import appevents
            appevents.stop(self)
        except Exception as _fw_err:
            _fw_log("fwsketch/split.py: delete watch stop", _fw_err)

    def eventFilter(self, obj, event):
        if not isinstance(event, QtCore.QEvent):
            return False
        try:
            if event.type() not in (QtCore.QEvent.ShortcutOverride, QtCore.QEvent.KeyPress) \
                    or event.key() != QtCore.Qt.Key_Delete \
                    or event.modifiers() != QtCore.Qt.NoModifier:
                return False
            gdoc = Gui.ActiveDocument
            vp = gdoc.getInEdit() if gdoc is not None else None
            sketch = getattr(vp, "Object", None)
            if sketch is None or not sketch.isDerivedFrom("Sketcher::SketchObject"):
                return False
            view = gdoc.ActiveView
            try:
                ours = obj is view.graphicsView() or obj is view.graphicsView().viewport()
            except Exception:
                ours = False
            if not ours:
                return False        # a Delete typed into a box of a page
            if delete_split_point(sketch):
                event.accept()      # taken: no Delete shortcut runs after it
                return True
            return False
        except Exception as error:
            App.Console.PrintWarning("FreeCAD Split: %s\n" % error)
            return False


_watch = [None]


def start_delete_watch():
    if _watch[0] is None:
        _watch[0] = DeleteWatch()
    return _watch[0]


def start_split():
    gdoc, sketch = edited_sketch()
    t = SplitTool(gdoc, sketch)
    t.begin()
    return t
