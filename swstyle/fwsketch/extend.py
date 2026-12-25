# SPDX-License-Identifier: LGPL-2.1-or-later
"""Extend Entities on stock FreeCAD, as SolidWorks does it: move the pointer over a line or an arc and
the extension to the nearest entity it meets shows from the end nearest the pointer; a click makes
it, and the new end goes On edge of (or Coincident to the end of) the entity it reaches. The tool
stays for the next one until Esc or Select. FreeCAD's own Extend wants a second pick or a drag."""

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

from .vec import sub, length, dot
from .toolbase import SketchTool, edited_sketch, other_buttons
from . import toolbase
from . import trim as T
from . import helpers as H

EPS = 1e-7
TWO_PI = 2.0 * math.pi


def _midpoint_ids(sketch, geo):
    """Endpoints of one segment made symmetric about a separate point."""
    result = []
    for i, c in enumerate(sketch.Constraints):
        if (c.Type == "Symmetric" and c.First == c.Second == geo
                and {c.FirstPos, c.SecondPos} == {1, 2}
                and c.Third is not None and 0 <= c.Third < sketch.GeometryCount):
            if H.tag_of(sketch.Geometry[c.Third]) is not None:
                continue  # internal construction helper, handled by drop_middle
            if c.ThirdPos in (1, 2, 3):
                result.append(i)
    return result


def _confirm_midpoint():
    from PySide import QtWidgets
    box = QtWidgets.QMessageBox
    return box.warning(Gui.getMainWindow(), "Extend Entities",
                       "Extending this segment will remove its midpoint relation. Continue?",
                       box.Yes | box.No, box.No) == box.Yes


def drop_middle(sketch, geo):
    """Delete the hidden Midpoint Line helper that holds geo's middle on a curve (fix223): the
    extension moves the middle, and the solver would drag the curve it sits on (reviewer 11-19).
    Returns the deleted ids, highest first."""
    gone = set()
    for c in sketch.Constraints:
        if c.Type == "Symmetric" and c.First == geo and c.Second == geo and c.Third is not None and c.Third >= 0:
            t = H.tag_of(sketch.Geometry[c.Third])
            if t is not None and t[0] == "midline":
                gone.add(c.Third)
    for h in sorted(gone, reverse=True):
        sketch.delGeometry(h)       # its relations go with it
    return sorted(gone, reverse=True)


def _offset_ends(sketch, geo, pos):
    """The hidden lines of Offset Entities that hold this end square to the base's end (offsetentities.hidden_ends).
    SolidWorks extends an offset entity, and its base, without a word: they go, the offset's distance stays."""
    out = []
    for c in sketch.Constraints:
        if c.Type != "Coincident":
            continue
        for mine, other in (((c.First, c.FirstPos), c.Second), ((c.Second, c.SecondPos), c.First)):
            if mine == (geo, pos) and other is not None and 0 <= other < sketch.GeometryCount:
                tag = H.tag_of(sketch.Geometry[other])
                if tag is not None and tag[0] == "offsetend" and other not in out:
                    out.append(other)
    return out


def _drop(sketch, helpers):
    """Deletes hidden helper lines; returns their ids, highest first."""
    for h in sorted(helpers, reverse=True):
        sketch.delGeometry(h)       # its relations go with it
    return sorted(helpers, reverse=True)


def _lengthen(sketch, g, inc, pos):
    """FreeCAD's extend(), with the sketch written down first. It lengthens an arc in place and tells the undo step only
    afterwards, so the step noted the long arc as the old one: Undo, or a refused Extend, left it long, and the next
    solve pushed what hangs on it."""
    from .. import geomkeep
    sketch.Geometry = geomkeep.read(sketch)
    sketch.extend(g, inc, pos)


def _shift(i, gone):
    return i - sum(1 for h in gone if h < i) if i is not None and i >= 0 else i


def _endpoint_attachments(sketch, geo, pos):
    helpers = _offset_ends(sketch, geo, pos)
    for index, constraint in enumerate(sketch.Constraints):
        if constraint.First in helpers or constraint.Second in helpers:
            continue
        if (constraint.Type in ("Coincident", "PointOnObject", "Tangent", "Perpendicular")
                and constraint.IsActive and constraint.Driving
                and (geo, pos) in ((constraint.First, constraint.FirstPos),
                                   (constraint.Second, constraint.SecondPos))):
            yield index, constraint


def _can_keep_attachment(sketch, constraint, point):
    if constraint.Type != "PointOnObject":
        return False
    if constraint.Second < 0:
        return True  # The solver can validate a fixed sketch axis or external curve.
    target = sketch.Geometry[constraint.Second]
    if target.TypeId == "Part::GeomLineSegment":
        direction = target.EndPoint - target.StartPoint
        return T.V(point).distanceToLine(target.StartPoint, direction) <= EPS
    return T.near_curve(target, point, EPS)


def _others(sketch, geo, geometry):
    from . import unseen
    skip = unseen.ids(sketch)               # an ellipse's axes, a spline's circles, hidden helpers: nobody drew them
    out = [(i, h) for i, h in enumerate(geometry) if i != geo and i not in skip]
    try:
        out += [(-(k + 1), h) for k, h in enumerate(sketch.ExternalGeo) if k >= 2]
    except Exception as _fw_err:
        _fw_log("fwsketch/extend.py:40", _fw_err)
    return out


def _hits(curve, sketch, geo, geometry):
    """(index, point) where curve meets the others; curve is a curve, or a function that gives it for each other one."""
    for i, h in _others(sketch, geo, geometry):
        try:
            points = (curve(h) if callable(curve) else curve).intersect(h)
        except Exception:
            continue
        for p in points:
            yield i, ((p.X, p.Y) if hasattr(p, "X") else (p.x, p.y))


def extension(sketch, geo, pointer, geometry=None):
    """(end pos 1/2, increment, reached point, target geo, end point before) for extending geo at
    its end nearest pointer, or None when nothing is met. A line's increment is a length, an arc's
    an angle (SketchObject.extend)."""
    geometry = sketch.Geometry if geometry is None else geometry
    g = geometry[geo]
    # Sketcher numbers circular endpoints counterclockwise even if the
    # underlying OCC curve runs about the negative Z axis.
    s, e = T.pt(sketch.getPoint(geo, 1)), T.pt(sketch.getPoint(geo, 2))
    pos = 1 if length(sub(pointer, s)) < length(sub(pointer, e)) else 2
    end = s if pos == 1 else e
    best = None
    if g.TypeId == "Part::GeomLineSegment":
        other = e if pos == 1 else s
        d = sub(end, other)
        n = length(d)
        if n < EPS:
            return None
        u = (d[0] / n, d[1] / n)
        whole = Part.Line(T.V(end), T.V((end[0] + u[0], end[1] + u[1])))

        def ray(h):
            """The way ahead, as far as h goes. An endless line's intersect() misses one spline in seven."""
            if h.TypeId in ("Part::GeomLineSegment", "Part::GeomArcOfParabola", "Part::GeomArcOfHyperbola"):
                return whole        # (how far a parabola goes, its radius and center don't tell)
            if hasattr(h, "getPoles"):
                far = max((q - T.V(end)).Length for q in h.getPoles())
            elif hasattr(h, "Location"):
                far = (h.Location - T.V(end)).Length + getattr(h, "MajorRadius", 0.0) + getattr(h, "Radius", 0.0)
            else:
                return whole
            far = 1.1 * far + 1.0
            return Part.LineSegment(T.V(end), T.V((end[0] + u[0] * far, end[1] + u[1] * far)))
        for i, q in _hits(ray, sketch, geo, geometry):
            t = dot(sub(q, end), u)
            if t > 1e-6 and (best is None or t < best[1]):
                best = (pos, t, q, i, end)
        return best
    if g.TypeId == "Part::GeomArcOfCircle":
        center = g.Location if hasattr(g, "Location") else g.Center
        c = T.pt(center)
        circle = Part.Circle(center, App.Vector(0, 0, 1), g.Radius)
        a_end = math.atan2(end[1] - c[1], end[0] - c[0])
        for i, q in _hits(circle, sketch, geo, geometry):
            a = math.atan2(q[1] - c[1], q[0] - c[0])
            # away from the arc: clockwise from its start, counter-clockwise from its end
            sweep = T.ccw(a, a_end) if pos == 1 else T.ccw(a_end, a)
            free = TWO_PI - T.ccw(g.FirstParameter, g.LastParameter)
            if 1e-6 < sweep < free - 1e-6 and (best is None or sweep < best[1]):
                best = (pos, sweep, q, i, end)
        return best
    return None


def _preview_points(sketch, geo, ext, geometry=None):
    g = (sketch.Geometry if geometry is None else geometry)[geo]
    pos, inc, q, _, end = ext
    if g.TypeId == "Part::GeomLineSegment":
        return [end, q]
    c, r = T.pt(g.Location if hasattr(g, "Location") else g.Center), g.Radius
    a0 = math.atan2(end[1] - c[1], end[0] - c[0])
    sign = -1.0 if pos == 1 else 1.0
    return [(c[0] + r * math.cos(a0 + sign * inc * k / 24.0), c[1] + r * math.sin(a0 + sign * inc * k / 24.0))
            for k in range(25)]


def _target_end(sketch, target, point):
    if target < 0 or not hasattr(sketch.Geometry[target], "StartPoint"):
        return None
    for pos in (1, 2):
        v = sketch.getPoint(target, pos)
        if math.hypot(v.x - point[0], v.y - point[1]) < 1e-6:
            return pos
    return None


def _end_under(sketch):
    """fix278: the line or arc whose free end is under the pointer (FreeCAD preselects the end
    point there, not the curve). SolidWorks extends a line clicked right at its end (Exercise 13)."""
    from .toolbase import preselected_subs
    subs = preselected_subs(sketch)
    sub = subs[0] if subs else ""
    if not sub.startswith("Vertex"):
        return None
    try:
        geo, pos = sketch.getGeoVertexIndex(int(sub[6:]) - 1)
    except Exception:
        return None
    if pos not in (1, 2) or geo < 0:
        return None
    for c in sketch.Constraints:            # a corner shared with another curve is not a free end
        if c.Type in ("Coincident", "Tangent", "Perpendicular") and ((c.First == geo and c.FirstPos == pos) or
                                                     (c.Second == geo and c.SecondPos == pos)):
            return None
    return geo


class ExtendTool(SketchTool):
    def __init__(self, gdoc, sketch):
        super().__init__(gdoc, sketch)
        self.reset()

    def icon_name(self):
        return "Sketcher_Pointer_Extension"

    def title(self):
        return "Extend Entities"

    def starts_click_drag(self):
        return False

    def reset(self):
        super().reset()
        self.hover = None
        self.ext = None
        self._attachments = {}
        self.last = None        # (geo, target, point) of the last extension, for tests

    def _filter(self, obj, event):
        # mouse moves pass through, so FreeCAD preselects the curve under the pointer (as Trim)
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
        geo = T.hovered_edge(sk)
        if geo is None:
            geo = _end_under(sk)
        geometry = sk.Geometry if geo is not None and 0 <= geo < sk.GeometryCount else None
        ok = (geometry is not None and geometry[geo].TypeId in ("Part::GeomLineSegment", "Part::GeomArcOfCircle")
              and T.near_curve(geometry[geo], d.position, 8.0 * px))
        self.hover = geo if ok else None
        self.ext = extension(sk, geo, d.position, geometry) if ok else None
        self.preview([_preview_points(sk, geo, self.ext, geometry)] if self.ext else [])
        return []

    def on_click(self, d):
        if self.hover is None or self.ext is None:
            geo = T.hovered_edge(self.sketch, d.position, self.pixel)
            if geo is None and not toolbase.preselected_subs(self.sketch):
                return
            known = geo is not None and 0 <= geo < self.sketch.GeometryCount and self.sketch.Geometry[geo].TypeId in (
                "Part::GeomLineSegment", "Part::GeomArcOfCircle")
            toolbase.tell("Nothing lies ahead of this end to extend to." if known else
                          "Only lines and arcs can be extended.")
            return
        geo, (pos, inc, q, target, _) = self.hover, self.ext
        sk = self.sketch
        key = sk.Geometry[geo].Tag, pos

        def body():
            stationary = sk.getPoint(geo, 3 - pos)
            remove = midpoints + ([replace] if replace is not None else [])
            for index in sorted(remove, reverse=True):
                sk.delConstraint(index)
            gone = _drop(sk, _offset_ends(sk, geo, pos))
            g, tgt = _shift(geo, gone), _shift(target, gone)
            gone = drop_middle(sk, g)
            g, tgt = _shift(g, gone), _shift(tgt, gone)
            at_end = _target_end(sk, tgt, q)
            _lengthen(sk, g, inc, pos)
            if at_end is not None:
                constraint = Sketcher.Constraint("Coincident", g, pos, tgt, at_end)
            else:
                constraint = Sketcher.Constraint("PointOnObject", g, pos, tgt)
            added = sk.addConstraint(constraint)
            if (sk.solve() != 0 or (sk.getPoint(g, pos) - T.V(q)).Length > 1e-6
                    or (sk.getPoint(g, 3 - pos) - stationary).Length > 1e-6):
                raise ValueError("Existing sketch relations prevent extending this endpoint.")
            return sk.Constraints[added].Content

        Gui.Selection.clearPreselection()
        self.last = None
        try:
            # Only replace the contact made by this tool. Keeping both contacts would
            # let the solver pull the old boundary onto the new boundary.
            previous = self._attachments.get(key)
            replace = None
            for index, constraint in _endpoint_attachments(sk, geo, pos):
                if replace is None and constraint.Content == previous:
                    replace = index
                elif not _can_keep_attachment(sk, constraint, q):
                    raise ValueError("Existing sketch relations prevent extending this endpoint.")
            midpoints = _midpoint_ids(sk, geo)
            if midpoints:
                # The modal dialog takes the mouse release from the viewport.
                self._press = None
            if midpoints and not _confirm_midpoint():
                self.hover = self.ext = None
                self.preview([])
                return
            self._attachments[key] = self.transaction("Extend edge", body)
            self.last = (geo, target, q)
        except Exception as e:
            # Refresh the edit display after an aborted transaction, which
            # otherwise keeps showing the rejected extension until the next solve.
            try:
                sk.solve()
                self.snapper.sketch_changed()
            except Exception as error:
                _fw_log("extend.rollback", error)
            App.Console.PrintError("FreeCAD Extend: %s\n" % e)
            Gui.getMainWindow().statusBar().showMessage(str(e), 6000)
        self.hover = self.ext = None
        self.preview([])


def extend_end(sketch, geo, pointer):
    """Extend line or arc geo at its end nearest pointer to the next entity it meets, held there with
    a Coincident or Point On relation (Power trim with Shift, as SOLIDWORKS "Extending with Power
    Trim"). Runs inside the caller's undo step. Returns (target geo, point reached) or None when the
    end meets nothing; raises ValueError when the sketch's relations keep the end where it is."""
    sk = sketch
    if not (0 <= geo < sk.GeometryCount) or sk.Geometry[geo].TypeId not in ("Part::GeomLineSegment",
                                                                            "Part::GeomArcOfCircle"):
        return None
    ext = extension(sk, geo, pointer)
    if ext is None:
        return None
    pos, inc, q, target, _ = ext
    for _index, constraint in _endpoint_attachments(sk, geo, pos):
        if not _can_keep_attachment(sk, constraint, q):
            raise ValueError("Existing sketch relations prevent extending this endpoint.")
    stationary = sk.getPoint(geo, 3 - pos)
    gone = _drop(sk, _offset_ends(sk, geo, pos))
    g, tgt = _shift(geo, gone), _shift(target, gone)
    gone = drop_middle(sk, g)
    g, tgt = _shift(g, gone), _shift(tgt, gone)
    at_end = _target_end(sk, tgt, q)
    _lengthen(sk, g, inc, pos)
    if at_end is not None:
        sk.addConstraint(Sketcher.Constraint("Coincident", g, pos, tgt, at_end))
    else:
        sk.addConstraint(Sketcher.Constraint("PointOnObject", g, pos, tgt))
    if (sk.solve() != 0 or (sk.getPoint(g, pos) - T.V(q)).Length > 1e-6
            or (sk.getPoint(g, 3 - pos) - stationary).Length > 1e-6):
        raise ValueError("Existing sketch relations prevent extending this endpoint.")
    return tgt, q


def start_extend():
    gdoc, sketch = edited_sketch()
    t = ExtendTool(gdoc, sketch)
    t.begin()
    return t
