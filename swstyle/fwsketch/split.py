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
        return p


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


ORIENTATION = ("Horizontal", "Vertical", "Angle")


def split_line(sketch, geo, at):
    """Line geo split at point at into two lines joined end to end, without SketchObject.split: the far end's
    relations go to the second line, a length along the line spans both (jogline.cut), and the line's own
    Horizontal / Vertical / Angle holds both pieces, as FreeCAD's split copies it."""
    import Sketcher as _S
    from .. import jogline
    g = sketch.Geometry[geo]
    d = g.EndPoint - g.StartPoint
    q = g.StartPoint + d * ((App.Vector(at[0], at[1], 0) - g.StartPoint).dot(d) / d.Length ** 2)
    own = [c for c in sketch.Constraints if c.Type in ORIENTATION and c.First == geo and int(c.FirstPos) == 0
           and c.Second in (-2000, None)]
    last = jogline.cut(sketch, geo, q, q)
    sketch.addConstraint(_S.Constraint("Coincident", geo, 2, last, 1))
    for c in own:
        if c.Type == "Angle":
            sketch.addConstraint(_S.Constraint("Angle", last, c.Value))
        else:
            sketch.addConstraint(_S.Constraint(c.Type, last))
    return last


def split(sketch, geo, at):
    """Splits geo at sketch point at; returns the ids of the pieces' (the first, the second)."""
    before = sketch.GeometryCount
    if line_safe_on() and sketch.Geometry[geo].TypeId == "Part::GeomLineSegment":
        split_line(sketch, geo, at)
    else:
        sketch.split(geo, App.Vector(at[0], at[1], 0))
    sketch.solve()
    return before


def split_closed(sketch, geo, first, second):
    """A closed entity split at two points: two pieces end to end."""
    if closed_tie_on() and sketch.Geometry[geo].TypeId == "Part::GeomCircle":
        # FreeCAD's split of the opened arc fails ("Geom_TrimmedCurve::U1 == U2") when the second point's
        # angle is below the first's (a first click just under the circle's right quadrant): open the
        # circle at the point with the smaller angle
        c = sketch.Geometry[geo].Center

        def angle(p):
            return math.atan2(p[1] - c.y, p[0] - c.x) % (2 * math.pi)
        if angle(second) < angle(first):
            first, second = second, first
    sketch.split(geo, App.Vector(first[0], first[1], 0))      # FreeCAD: the closed curve opens there
    sketch.solve()
    piece = geo if geo < sketch.GeometryCount and not is_closed(sketch.Geometry[geo]) else sketch.GeometryCount - 1
    for i in (geo, sketch.GeometryCount - 1):
        if 0 <= i < sketch.GeometryCount and not is_closed(sketch.Geometry[i]) and \
                sketch.Geometry[i].TypeId != "Part::GeomPoint":
            try:
                if T.near_curve(sketch.Geometry[i], second, 1e-6):
                    piece = i
                    break
            except Exception as _fw_err:
                _fw_log("fwsketch/split.py:78", _fw_err)
    sketch.split(piece, App.Vector(second[0], second[1], 0))
    sketch.solve()
    if closed_tie_on():
        tie_open_point(sketch, first)


def closed_tie_on():
    """A closed entity split at two points: its two pieces are tied (Coincident) at both split points, as
    SOLIDWORKS' two split points hold them; FreeCAD's split opens the curve at the first point and leaves
    the pieces free there. On by default (splitpton050): Sketcher/General FwSplitClosedTie."""
    try:
        return App.ParamGet(GENERAL).GetBool("FwSplitClosedTie", True)
    except Exception:
        return False


def tie_open_point(sketch, at):
    """Coincident between the two piece ends at point at, when nothing ties them yet."""
    p = App.Vector(at[0], at[1], 0)
    ends = []
    for h, g in enumerate(sketch.Geometry):
        if not hasattr(g, "StartPoint") or g.TypeId == "Part::GeomPoint":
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
        self.pending = None      # (geo, point, point id) of the first split point on a closed entity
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
        geo = T.hovered_edge(sk)
        ok = geo is not None and 0 <= geo < sk.GeometryCount and sk.Geometry[geo].TypeId in SPLITTABLE
        if ok and not T.near_curve(sk.Geometry[geo], d.position, 8.0 * px):
            ok = False
        self.hover = geo if ok else None
        self.at = on_curve(sk.Geometry[geo], d.position) if ok else None
        self.preview([], points=[self.at] if self.at else [])
        return []

    def end(self):
        self._drop_pending()
        super().end()

    def _drop_pending(self):
        pending, self.pending = self.pending, None
        if pending is None:
            return
        sk = self.sketch
        try:
            pid = pending[2]
            if pid < sk.GeometryCount and sk.Geometry[pid].TypeId == "Part::GeomPoint":
                sk.Document.openTransaction("Split Entities")
                try:
                    sk.delGeometry(pid)
                except BaseException:
                    try:
                        sk.Document.abortTransaction()
                    except Exception:
                        pass
                    raise
                sk.Document.commitTransaction()
                sk.Document.recompute()
        except Exception as _fw_err:
            _fw_log("fwsketch/split.py:142", _fw_err)

    def on_click(self, d):
        if self.hover is None or self.at is None:
            return
        geo, at = self.hover, self.at
        sk = self.sketch
        try:
            Gui.Selection.rmPreselect()
        except Exception as _fw_err:
            _fw_log("fwsketch/split.py:152", _fw_err)
        try:
            if is_closed(sk.Geometry[geo]):
                if self.pending is None or self.pending[0] != geo:
                    self._drop_pending()

                    def mark():
                        pid = sk.addGeometry(Part.Point(App.Vector(at[0], at[1], 0)), False)
                        sk.addConstraint(Sketcher.Constraint("PointOnObject", pid, 1, geo))
                        return pid
                    pid = self.transaction("Split point", mark)
                    self.pending = (geo, at, pid)
                    self.last = ("point", geo, at)
                else:
                    first = sk.getPoint(self.pending[2], 1)
                    pid = self.pending[2]
                    self.pending = None

                    def body():
                        sk.delGeometry(pid)
                        g = geo if geo < pid else geo - 1
                        split_closed(sk, g, (first.x, first.y), at)
                    self.transaction("Split Entities", body)
                    self.last = ("closed", geo, at)
            else:
                self.transaction("Split Entities", lambda: split(sk, geo, at))
                self.last = ("open", geo, at)
        except Exception as e:
            App.Console.PrintError("FreeCAD Split: %s\n" % e)
        self.hover = self.at = None
        self.preview([])


# --------------------------------------------------------------------------- deleting a split point


def delete_joins_on():
    """Delete on a split point combines the two entities it joins back into one, as SOLIDWORKS does
    (Combining Split Entities). Off by default: Sketcher/General FwSplitPointDeleteJoins; off, Delete on
    the point takes its relations away, as FreeCAD does."""
    try:
        return App.ParamGet(GENERAL).GetBool("FwSplitPointDeleteJoins", False)
    except Exception:
        return False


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
    tied = any(c.Type == "Coincident" and {(c.First, int(c.FirstPos)), (c.Second, int(c.SecondPos))} == {(g, pos), (h, hp)}
               for c in sketch.Constraints)
    return ((g, pos), (h, hp)) if tied else None


DROPPED_ON_EDGE = ("Distance", "DistanceX", "DistanceY")       # a length of one piece means nothing once joined


def join(sketch, a, a_end, b, b_end):
    """Makes a the whole of a and b and deletes b. b's far end and b's relations to other entities move to a;
    relations at the split point, between a and b, and lengths of a piece go."""
    ga, gb = sketch.Geometry[a], sketch.Geometry[b]
    far = sketch.getPoint(b, 3 - b_end)
    if ga.TypeId == "Part::GeomLineSegment":
        whole = Part.LineSegment(far, ga.EndPoint) if a_end == 1 else Part.LineSegment(ga.StartPoint, far)
        new_far = a_end
    else:
        circle = Part.Circle(ga.Center, App.Vector(0, 0, 1), ga.Radius)
        if a_end == 2:          # b runs on from a's end
            whole = Part.ArcOfCircle(circle, ga.FirstParameter, ga.FirstParameter
                                     + (ga.LastParameter - ga.FirstParameter) + (gb.LastParameter - gb.FirstParameter))
        else:                   # b runs into a's start
            whole = Part.ArcOfCircle(circle, ga.LastParameter - (ga.LastParameter - ga.FirstParameter)
                                     - (gb.LastParameter - gb.FirstParameter), ga.LastParameter)
        new_far = a_end
    construction = bool(sketch.getConstruction(a))

    def ref(geo, pos):
        """(geo, pos) after the join, or None when the relation goes."""
        if geo == b:
            if pos == b_end:
                return None
            if pos == 3 - b_end:
                return a, new_far
            return a, pos       # the edge or the centre
        if geo == a and pos == a_end:
            return None
        return (geo - 1 if geo > b else geo), pos

    kept = []
    for c in sketch.Constraints:
        refs = [(c.First, int(c.FirstPos)), (c.Second, int(c.SecondPos)), (c.Third, int(c.ThirdPos))]
        used = [r for r in refs if r[0] is not None and r[0] >= 0]
        if c.Type in DROPPED_ON_EDGE and used in ([(a, 0)], [(b, 0)]):
            continue            # the length of one piece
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
        if c.Type in ("Tangent", "Equal", "Parallel", "Perpendicular") and [n[0] for n in new[:2]] == [a, a]:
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
    geometry = sketch.Geometry
    geometry[a] = whole
    del geometry[b]
    sketch.deleteAllConstraints()
    sketch.Geometry = geometry
    if construction:
        sketch.setConstruction(a if a < b else a - 1, True)
    if kept:
        sketch.addConstraint(kept)
    # copies of one relation on both pieces (Horizontal on each) are one relation too many now
    for _ in range(8):
        sketch.solve()
        red = sorted(set(sketch.RedundantConstraints), reverse=True)
        if not red:
            break
        sketch.delConstraint(red[0] - 1)
    return a if a < b else a - 1


def delete_split_point(sketch):
    """FreeCAD's Delete with a split point picked alone (FwSplitPointDeleteJoins on): the two entities become
    one, in one undo step. True when it did; False leaves Delete to FreeCAD."""
    if not delete_joins_on():
        return False
    picks = []
    for sel in Gui.Selection.getSelectionEx():
        for sub in sel.SubElementNames:
            picks.append(sub.split(".")[-1])
    if len(picks) != 1 or not picks[0].startswith("Vertex") or not picks[0][6:].isdigit():
        return False
    found = split_point(sketch, int(picks[0][6:]) - 1)
    if found is None:
        return False
    (a, a_end), (b, b_end) = found
    doc = sketch.Document
    doc.openTransaction("Delete")
    try:
        join(sketch, a, a_end, b, b_end)
    except Exception:
        doc.abortTransaction()
        raise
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
                    or event.modifiers() != QtCore.Qt.NoModifier or not delete_joins_on():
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
