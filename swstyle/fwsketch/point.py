# SPDX-License-Identifier: LGPL-2.1-or-later
"""Point on stock FreeCAD (DrawSketchHandlerPoint.h), as SolidWorks sketches one: each click places
a sketch point, snapped like any other pick, with its automatic relations (Coincident to the end or
centre picked, Midpoint at the middle of a line, On edge on a curve). The tool stays for the next
point (SolidWorks' Point tool keeps running until Esc or Select)."""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


import FreeCAD as App
import Part
from PySide import QtCore

from . import inference as I
from . import relations as R
from .toolbase import SketchTool, edited_sketch


class PointTool(SketchTool):
    def __init__(self, gdoc, sketch):
        super().__init__(gdoc, sketch)
        from .. import sketchtoolpm, holeposition
        page = sketchtoolpm.current()
        self.rings = page._preview if isinstance(page, holeposition.HolePositionPage) and page.sketch is sketch else None
        self.reset()

    def _filter(self, obj, event):
        if self.rings is not None and obj is self.viewport:
            if event.type() == QtCore.QEvent.Leave:
                self.rings.hide_cursor()
        return super()._filter(obj, event)

    def end(self):
        rings, self.rings = self.rings, None
        try:
            if rings is not None:
                rings.hide_cursor()
        finally:
            super().end()

    def icon_name(self):
        return "Sketcher_Pointer_Create_Point"

    def title(self):
        return "Point"

    def reset(self):
        super().reset()
        self.sug = []

    def on_move(self, p, px):
        self.snapper.set_reference(None)
        d = self.snap(p, px)
        center = self.snapper.ctrl_vertex(d, circle_center=True)
        self.preview([], points=[d.position])
        if self.rings is not None:
            self.rings.move_cursor(d.position)
        self.readout(d.position, "")
        if center:
            self.sug = [R.Suggestion("Coincident", d.geo, d.pos)]
        else:
            self.sug = self.seek(d.position, (0.0, 0.0), R.VERTEX)
        return self.sug

    def on_click(self, d):
        pos, sug = d.position, list(self.sug)

        def body():
            geo = self.add_geometry(Part.Point(App.Vector(pos[0], pos[1], 0)))     # For construction on the page
            self.add_relations(sug, geo, I.START)
            self.sketch.solve()
            return geo

        self.transaction("Add sketch point", body)
        # SolidWorks keeps the Point tool running for the next point
        self.reset()
        self._move()


def picked_lines(sketch):
    """The two sketch lines picked (Edge names), else None."""
    import FreeCADGui as Gui
    out = []
    try:
        for entry in Gui.Selection.getSelectionEx(sketch.Document.Name):
            if entry.Object is not sketch:
                continue
            for sub in entry.SubElementNames:
                name = sub.rsplit(".", 1)[-1]
                if not name.startswith("Edge"):
                    return None
                g = int(name[4:]) - 1
                if sketch.Geometry[g].TypeId != "Part::GeomLineSegment":
                    return None
                out.append(g)
    except Exception:
        return None
    return out if len(out) == 2 else None


def virtual_sharp(sketch, a, b):
    """SolidWorks' virtual sharp: two lines picked and then Point puts a point where the lines
    would meet if they ran on (a construction point On both lines), for dimensions to the corner a
    fillet or chamfer took away. Returns its geometry index, or None for parallel lines."""
    import Sketcher
    la, lb = sketch.Geometry[a], sketch.Geometry[b]
    d1, d2 = la.EndPoint - la.StartPoint, lb.EndPoint - lb.StartPoint
    den = d1.x * d2.y - d1.y * d2.x
    if abs(den) < 1e-12:
        return None
    w = lb.StartPoint - la.StartPoint
    t = (w.x * d2.y - w.y * d2.x) / den
    p = la.StartPoint + d1 * t
    doc = sketch.Document
    doc.openTransaction("Virtual Sharp")
    try:
        g = sketch.addGeometry(Part.Point(App.Vector(p.x, p.y, 0)), True)
        sketch.addConstraint([Sketcher.Constraint("PointOnObject", g, 1, a), Sketcher.Constraint("PointOnObject", g, 1, b)])
    except BaseException:
        try:
            doc.abortTransaction()
        except Exception:
            pass
        raise
    doc.commitTransaction()
    sketch.solve()
    sketch.recompute()
    return g


def arcs_on():
    """Sketcher/General FwVirtualSharpArcs (default off): a virtual sharp also between a line and an arc
    or two arcs (SolidWorks), not only two lines."""
    from .toolbase import param_bool, GENERAL_GROUP
    return param_bool(GENERAL_GROUP, "FwVirtualSharpArcs", False)


def picked_curves(sketch):
    """The two sketch lines, arcs or circles picked, at least one of them an arc or circle, else None."""
    import FreeCADGui as Gui
    out = []
    try:
        for entry in Gui.Selection.getSelectionEx(sketch.Document.Name):
            if entry.Object is not sketch:
                continue
            for sub in entry.SubElementNames:
                name = sub.rsplit(".", 1)[-1]
                if not name.startswith("Edge"):
                    return None
                g = int(name[4:]) - 1
                if not isinstance(sketch.Geometry[g], (Part.LineSegment, Part.ArcOfCircle, Part.Circle)):
                    return None
                out.append(g)
    except Exception:
        return None
    if len(out) != 2 or all(isinstance(sketch.Geometry[g], Part.LineSegment) for g in out):
        return None
    return out


def _crossings(ga, gb):
    """Where the line through ga (or ga's whole circle) meets gb's: [(x, y)]."""
    import math
    if isinstance(gb, Part.LineSegment):
        ga, gb = gb, ga
    if isinstance(ga, Part.LineSegment):
        p, d = ga.StartPoint, ga.EndPoint - ga.StartPoint
        c, r = gb.Center, gb.Radius
        w = p - c
        A = d.x * d.x + d.y * d.y
        B = 2.0 * (w.x * d.x + w.y * d.y)
        C = w.x * w.x + w.y * w.y - r * r
        disc = B * B - 4.0 * A * C
        if A < 1e-24 or disc < -1e-9 * max(1.0, B * B):
            return []
        root = math.sqrt(max(0.0, disc))
        return [(p.x + d.x * t, p.y + d.y * t) for t in {(-B - root) / (2 * A), (-B + root) / (2 * A)}]
    c1, r1, c2, r2 = ga.Center, ga.Radius, gb.Center, gb.Radius
    dx, dy = c2.x - c1.x, c2.y - c1.y
    dist = math.hypot(dx, dy)
    if dist < 1e-12 or dist > r1 + r2 + 1e-9 or dist < abs(r1 - r2) - 1e-9:
        return []
    a = (r1 * r1 - r2 * r2 + dist * dist) / (2 * dist)
    h = math.sqrt(max(0.0, r1 * r1 - a * a))
    mx, my = c1.x + a * dx / dist, c1.y + a * dy / dist
    return [(mx - h * dy / dist, my + h * dx / dist), (mx + h * dy / dist, my - h * dx / dist)]


def _ends(g):
    try:
        return [(g.StartPoint.x, g.StartPoint.y), (g.EndPoint.x, g.EndPoint.y)]
    except Exception:
        return []        # a full circle has no ends


def virtual_sharp_curves(sketch, a, b):
    """SolidWorks' virtual sharp of a line and an arc, or two arcs: a construction point On both where
    they would meet if they ran on (the arcs on round their circles). Of two such points, the one
    nearest the gap between the entities' nearest ends. Its geometry index, or None when they never meet."""
    import Sketcher
    ga, gb = sketch.Geometry[a], sketch.Geometry[b]
    found = _crossings(ga, gb)
    if not found:
        return None
    ea, eb = _ends(ga), _ends(gb)
    if ea and eb:
        pa, pb = min(((p, q) for p in ea for q in eb), key=lambda x: (x[0][0] - x[1][0]) ** 2 + (x[0][1] - x[1][1]) ** 2)
        gap = ((pa[0] + pb[0]) / 2, (pa[1] + pb[1]) / 2)
    elif ea or eb:
        gap = (ea or eb)[0] if len(ea or eb) == 1 else min(ea or eb, key=lambda e: min(
            (e[0] - f[0]) ** 2 + (e[1] - f[1]) ** 2 for f in found))
    else:
        gap = found[0]
    x, y = min(found, key=lambda f: (f[0] - gap[0]) ** 2 + (f[1] - gap[1]) ** 2)
    doc = sketch.Document
    doc.openTransaction("Virtual Sharp")
    try:
        g = sketch.addGeometry(Part.Point(App.Vector(x, y, 0)), True)
        sketch.addConstraint([Sketcher.Constraint("PointOnObject", g, 1, a), Sketcher.Constraint("PointOnObject", g, 1, b)])
    except BaseException:
        try:
            doc.abortTransaction()
        except Exception:
            pass
        raise
    doc.commitTransaction()
    sketch.solve()
    sketch.recompute()
    return g


def start_point():
    gdoc, sketch = edited_sketch()
    lines = picked_lines(sketch)
    made = None
    if lines is None and arcs_on():
        curves = picked_curves(sketch)
        if curves is not None:
            made = virtual_sharp_curves(sketch, *curves)
            lines = curves if made is not None else None
    if lines is not None:
        if made is None:
            made = virtual_sharp(sketch, *lines)
        if made is not None:
            import FreeCADGui as Gui
            Gui.Selection.clearSelection()
            try:
                Gui.getMainWindow().statusBar().showMessage("Virtual sharp added", 4000)
            except Exception as _fw_err:
                _fw_log("fwsketch/point.py:120", _fw_err)
            return None
    tool = PointTool(gdoc, sketch)
    tool.begin()
    return tool
