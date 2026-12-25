# SPDX-License-Identifier: LGPL-2.1-or-later
"""The curves of a sketch that nobody drew: an ellipse's axes, a spline's control circles and the
hidden helpers of the tools (helpers.py). They never cut what is trimmed or stop what is extended,
and a spline that is trimmed or split keeps its points.

FreeCAD's trim() cuts at every curve of the sketch. After a size on an ellipse (its axes exist from
then on) Trim stopped where the axes meet it, and on every spline where a control circle crosses it.
"""

from contextlib import contextmanager

import Part

from . import helpers

TOL = 1e-6
REACH = 1e-3
SIDES = ("First", "Second", "Third")
SPLINE = "Part::GeomBSplineCurve"


def _log(where, err):
    helpers._log("unseen %s" % where, err)


def ids(sketch):
    """The indexes of the sketch's curves and points nobody drew."""
    try:
        return {i for i, f in enumerate(sketch.GeometryFacadeList)
                if f.InternalType != "None" or f.hasExtensionOfName(helpers.TAG)}
    except Exception as err:
        _log("facades", err)
        return set(helpers.helper_ids(sketch, sketch.Geometry))


def _index(sketch):
    """{lasting id: index}"""
    return {sketch.getGeometryId(i): i for i in range(sketch.GeometryCount)}


def _crosses(curve, other):
    """other meets curve somewhere else than at curve's own ends. A line that only just reaches the curve counts:
    FreeCAD's trim() cuts there too."""
    places = []
    try:
        places = [(p.X, p.Y) if hasattr(p, "X") else (p.x, p.y) for p in curve.intersect(other)]
    except Exception as err:
        _log("intersect", err)
    if hasattr(other, "StartPoint"):
        for p in (other.StartPoint, other.EndPoint):
            q = curve.value(curve.parameter(p))
            if (q - p).Length < REACH:
                places.append((p.x, p.y))
    ends = [] if curve.TypeId in ("Part::GeomCircle", "Part::GeomEllipse") else [curve.StartPoint, curve.EndPoint]
    return any(all(abs(e.x - x) > TOL or abs(e.y - y) > TOL for e in ends) for x, y in places)


def _key(c, lasting):
    """A relation by the lasting ids of what it is on: relations are numbered anew when one goes."""
    return (c.Type, c.Name) + tuple((lasting.get(getattr(c, s), getattr(c, s)), int(getattr(c, s + "Pos"))) for s in SIDES)


@contextmanager
def apart(sketch, geo):
    """While this lasts, no curve nobody drew crosses entity geo: those that do lie far away, their
    relations off, and come back to their place at the end."""
    geometry = sketch.Geometry
    curve = geometry[geo]
    crossing = [i for i in ids(sketch) if i != geo and not isinstance(geometry[i], Part.Point)
                and _crosses(curve, geometry[i])]
    if not crossing:
        yield
        return
    import FreeCAD as App
    lasting = {i: sketch.getGeometryId(i) for i in range(len(geometry))}
    places = {lasting[i]: geometry[i].copy() for i in crossing}
    off = set()
    for k, c in enumerate(sketch.Constraints):
        if c.IsActive and any(getattr(c, s) in crossing for s in SIDES):
            sketch.setActive(k, False)
            off.add(_key(c, lasting))
    size = max([1.0] + [abs(v) for g in geometry if not isinstance(g, Part.Point)
                        for b in (g.toShape().BoundBox,) for v in (b.XMin, b.XMax, b.YMin, b.YMax)])
    from .. import geomkeep
    geos = geomkeep.read(sketch)
    for i in crossing:
        geos[i].translate(App.Vector(10.0 * size, 10.0 * size, 0))
    sketch.Geometry = geos
    try:
        yield
    finally:
        now = _index(sketch)
        geos = geomkeep.read(sketch)
        for last, place in places.items():
            i = now.get(last)
            if i is None:
                continue
            if isinstance(place, Part.LineSegment):
                geos[i].StartPoint, geos[i].EndPoint = place.StartPoint, place.EndPoint
            else:
                geos[i].Location = place.Location
        sketch.Geometry = geos
        lasting = {i: last for last, i in now.items()}
        for k, c in enumerate(sketch.Constraints):
            if not c.IsActive and _key(c, lasting) in off:
                sketch.setActive(k, True)


# --- splines -----------------------------------------------------------------------------------
class _Spline:
    """What spline geo carries besides its curve, taken off for a cut: its points, its control
    circles and the relations drawn to them."""

    def __init__(self, sketch, geo):
        from . import splineedit as E
        self.sketch = sketch
        self.last = sketch.getGeometryId(geo)
        self.style = E.is_style(sketch, geo)
        points, circles = E._aligned_points(sketch, geo), E.pole_circles(sketch, geo)
        self.dressed = bool(points or circles)
        self.relations = []
        if not self.dressed:
            self.known = set(_index(sketch))
            return
        if E.is_proportional(sketch, geo):
            E.set_proportional(sketch, geo, False)
            geo = _index(sketch)[self.last]
            points, circles = E._aligned_points(sketch, geo), E.pole_circles(sketch, geo)
        mine = set(points) | set(circles)
        geometry = sketch.Geometry
        places = {i: (geometry[i].X, geometry[i].Y) if i in points
                  else (geometry[i].Location.x, geometry[i].Location.y) for i in mine}
        lasting = {i: sketch.getGeometryId(i) for i in range(len(geometry))}
        formulas = {path.lstrip("."): formula for path, formula in sketch.ExpressionEngine}
        for k, c in enumerate(sketch.Constraints):
            used = [getattr(c, s) for s in SIDES]
            if c.Type in ("InternalAlignment", "Weight") or not mine.intersection(used):
                continue
            if c.Type == "Equal" and c.First in circles and c.Second in circles:
                continue
            on = {}
            for s, g in zip(SIDES, used):
                if g in mine:
                    on[s] = ("point" if g in points else "circle", places[g])
                elif g >= 0:
                    on[s] = ("id", lasting[g])
            formula = formulas.get("Constraints.%s" % c.Name if c.Name else "Constraints[%d]" % k)
            self.relations.append((c, on, formula, bool(getattr(c, "InVirtualSpace", False))))
        sketch.delGeometries(sorted(mine))
        self.known = set(_index(sketch))

    def geo(self):
        return _index(self.sketch)[self.last]

    def put_back(self):
        """Give each piece of the spline its points and circles, and what still has its place its
        relations."""
        from . import splineedit as E
        sketch = self.sketch
        pieces = [last for last, i in _index(sketch).items()
                  if (last == self.last or last not in self.known) and sketch.Geometry[i].TypeId == SPLINE]
        self._settle([_index(sketch)[last] for last in pieces])
        if not self.dressed:
            return
        for last in pieces:
            geo = _index(sketch)[last]
            E._expose(sketch, geo)
            if self.style:
                points = E._aligned_points(sketch, geo)
                if points:
                    sketch.delGeometries(sorted(points))
        if not self.relations or not pieces:
            return
        now = _index(sketch)
        geometry = sketch.Geometry
        points, circles = [], []
        for last in pieces:
            points += [(i, (geometry[i].X, geometry[i].Y)) for i in E._aligned_points(sketch, now[last])]
            circles += [(i, (geometry[i].Location.x, geometry[i].Location.y)) for i in E.pole_circles(sketch, now[last])]
        sketch.solve()
        for c, on, formula, virtual in self.relations:
            whole = True
            for s, (kind, what) in on.items():
                if kind == "id":
                    i = now.get(what)
                else:
                    i = next((i for i, (x, y) in (points if kind == "point" else circles)
                              if abs(x - what[0]) < TOL and abs(y - what[1]) < TOL), None)
                if i is None:
                    whole = False
                    break
                setattr(c, s, i)
            if whole:
                self._add(c, formula, virtual)

    def _settle(self, pieces):
        """Put the pieces' ends exactly where their relations want them. FreeCAD cuts to about 1e-10; from there the
        solver sometimes went off with the free part of the spline, by up to 0.06 mm."""
        from .. import geomkeep
        sketch = self.sketch
        geos = geomkeep.read(sketch)
        changed = False
        for c in sketch.Constraints:
            if c.First not in pieces or int(c.FirstPos) not in (1, 2) or c.Type not in ("PointOnObject", "Coincident"):
                continue
            curve = geos[c.First]
            index = 1 if int(c.FirstPos) == 1 else curve.NbPoles
            p = curve.getPole(index)
            try:
                if c.Type == "Coincident":
                    q = sketch.getPoint(c.Second, c.SecondPos)
                else:
                    other = geos[c.Second] if c.Second >= 0 else sketch.ExternalGeo[-c.Second - 1]
                    q = other.value(other.parameter(p))
            except Exception as err:
                _log("end", err)
                continue
            if 0 < (q - p).Length < 1e-5 and not curve.isPeriodic():
                curve.setPole(index, q)
                changed = True
        if changed:
            sketch.Geometry = geos

    def _add(self, c, formula, virtual):
        sketch = self.sketch
        k = None
        try:
            k = sketch.addConstraint(c)
            if sketch.solve() != 0:
                raise ValueError("held already")
            if formula:
                sketch.setExpression("Constraints[%d]" % k, formula)
            if virtual:
                sketch.setVirtualSpace(k, True)
        except Exception as err:
            _log("relation", err)
            if k is not None:
                sketch.delConstraint(k)
                sketch.solve()


def cut(sketch, geo, work):
    """work(index of geo) trims or splits entity geo as if the sketch held only what was drawn.
    Returns what work returns."""
    if sketch.Geometry[geo].TypeId != SPLINE:
        with apart(sketch, geo):
            return work(geo)
    spline = _Spline(sketch, geo)
    geo = spline.geo()
    with apart(sketch, geo):
        out = work(geo)
    spline.put_back()
    return out
