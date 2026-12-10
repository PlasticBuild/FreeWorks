# SPDX-License-Identifier: LGPL-2.1-or-later
"""Analytic section geometry of the measured ISO tapered-flange SB profile."""

from dataclasses import dataclass
from math import cos, pi, sin, tan


@dataclass(frozen=True)
class Section:
    flange_width: float
    depth: float
    web_thickness: float
    root_radius: float
    web_height: float
    angle: float
    toe_radius: float

    def quarter(self):
        half_web = self.web_thickness / 2
        web_height = self.web_height / 2
        outer_x = self.flange_width / 2
        outer_y = self.depth / 2
        c, s, t = cos(self.angle), sin(self.angle), tan(self.angle)
        root = self.root_radius
        toe = self.toe_radius
        root_centre_x = half_web + root
        root_x = root_centre_x - root * s
        root_y = web_height + root * c
        toe_centre_x = outer_x - toe
        toe_centre_y = root_y + (toe_centre_x - root_x) * t + toe / c
        return {
            "web": (half_web, web_height),
            "root_centre": (root_centre_x, web_height),
            "root_tangent": (root_x, root_y),
            "toe_tangent": (toe_centre_x + toe * s, toe_centre_y - toe * c),
            "toe_centre": (toe_centre_x, toe_centre_y),
            "toe_vertical": (outer_x, toe_centre_y),
            "outer": (outer_x, outer_y),
            "mid_web": (half_web, 0),
        }

    def curves(self):
        q = self.quarter()

        def point(name, sx, sy):
            x, y = q[name]
            return (sx * x, sy * y)

        def arc(names, sx, sy, radius):
            return (*[point(name, sx, sy) for name in names], radius)

        def edge(a, b, sa, sb=None, construction=False):
            return (point(a, *sa), point(b, *(sa if sb is None else sb)), construction)

        tr, tl, bl, br = (1, 1), (-1, 1), (-1, -1), (1, -1)
        root_a = ("root_centre", "root_tangent", "web")
        root_b = ("root_centre", "web", "root_tangent")
        toe_a = ("toe_centre", "toe_tangent", "toe_vertical")
        toe_b = ("toe_centre", "toe_vertical", "toe_tangent")
        arcs = (
            arc(root_a, *bl, self.root_radius), arc(root_b, *tl, self.root_radius),
            arc(root_a, *tr, self.root_radius), arc(root_b, *br, self.root_radius),
            arc(toe_a, *tl, self.toe_radius), arc(toe_a, *tr, self.toe_radius),
            arc(toe_b, *bl, self.toe_radius), arc(toe_b, *br, self.toe_radius),
        )
        lines = (
            edge("outer", "toe_vertical", bl), edge("toe_tangent", "root_tangent", bl),
            edge("web", "web", bl, tl), edge("root_tangent", "toe_tangent", tl),
            edge("toe_vertical", "outer", tl), edge("outer", "outer", tl, tr),
            edge("outer", "toe_vertical", tr), edge("toe_tangent", "root_tangent", tr),
            edge("web", "web", tr, br), edge("root_tangent", "toe_tangent", br),
            edge("toe_vertical", "outer", br), edge("outer", "outer", br, bl),
            edge("mid_web", "mid_web", bl, br, construction=True),
        )
        return arcs, lines


ACTIVE = Section(60, 120, 5, 8, 86.662, 0.16516050711622388, 4)

DRIVING_RADIUS = 33


def constraints(section):
    yield from (("Block", curve) for curve in (10, 13, 16, 19, 20))
    for toe, toe_end, flange, flange_end in ((8, 1, 19, 2), (12, 2, 13, 1),
                                             (14, 1, 13, 2), (18, 2, 19, 1)):
        yield "Vertical", toe
        yield "Coincident", toe, toe_end, flange, flange_end
    for taper, slope in ((9, section.angle), (11, pi - section.angle),
                         (15, section.angle - pi), (17, -section.angle)):
        yield "Angle", taper, slope
    connections = (
        ((1, 9, 2), (2, 10, 1)), ((1, 10, 2), (2, 11, 1)),
        ((1, 15, 2), (2, 16, 1)), ((1, 16, 2), (2, 17, 1)),
        ((2, 11, 2), (1, 12, 1)), ((1, 15, 1), (2, 14, 2)),
        ((2, 8, 2), (1, 9, 1)), ((1, 18, 1), (2, 17, 2)),
    )
    for arc, neighbours in enumerate(connections):
        for end, line, line_end in neighbours:
            yield "Tangent", arc, end, line, line_end
    yield "Radius", 0, section.root_radius
    yield from (("Equal", 0, arc) for arc in (1, 2, 3))
    yield from (("Radius", arc, section.toe_radius) for arc in (4, 5, 6, 7))


def vector(app, xy):
    return app.Vector(*xy, 0)


def midpoint(app, arc):
    centre, start, end, radius = arc
    c, a, b = (vector(app, xy) for xy in (centre, start, end))
    chord = a + b - 2 * c
    return c + chord * (radius / chord.Length)


def add_geometry(sketch, section):
    import FreeCAD as App
    import Part
    import Sketcher

    arcs, lines = section.curves()
    for arc in arcs:
        _, start, end, _ = arc
        sketch.addGeometry(Part.Arc(vector(App, start), midpoint(App, arc), vector(App, end)), False)
    for start, end, construction in lines:
        sketch.addGeometry(Part.LineSegment(vector(App, start), vector(App, end)), construction)
    sketch.addConstraint([Sketcher.Constraint(*args) for args in constraints(section)])
    sketch.renameConstraint(DRIVING_RADIUS, "RI")


def check_shape(sketch, section):
    import FreeCAD as App
    from .iso_pipe_profile import require

    require(sketch.getDriving(DRIVING_RADIUS) and sketch.solve() == 0 and sketch.FullyConstrained,
            "The beam sketch must solve with a driving root radius")
    arcs, lines = section.curves()
    geometry = sketch.Geometry
    require(tuple(item.TypeId for item in geometry) == ("Part::GeomArcOfCircle",) * 8 + ("Part::GeomLineSegment",) * 13,
            "Keep the measured eight arcs and thirteen lines of the beam sketch")
    for i, arc in enumerate(arcs):
        centre, start, end, radius = arc
        curve = geometry[i]
        value = curve.value((curve.FirstParameter + curve.LastParameter) / 2)
        require(not sketch.getConstruction(i) and abs(curve.Radius - radius) < 1e-6
                and (curve.Center - vector(App, centre)).Length < 1e-6
                and (value - midpoint(App, arc)).Length < 1e-6,
                "A beam fillet disagrees with the measured section")
        for point in (start, end):
            require(any((sketch.getPoint(i, pos) - vector(App, point)).Length < 1e-6 for pos in (1, 2)),
                    "A beam fillet lost a tangency point")
    for i, (start, end, construction) in enumerate(lines, 8):
        require(sketch.getConstruction(i) == construction
                and (sketch.getPoint(i, 1) - vector(App, start)).Length < 1e-6
                and (sketch.getPoint(i, 2) - vector(App, end)).Length < 1e-6,
                "A beam boundary line has an unexpected endpoint or construction flag")
    shape = sketch.Shape
    require(shape.isValid() and len(shape.Wires) == 1 and len(shape.Edges) == 20 and shape.Wires[0].isClosed(),
            "The beam must have one valid closed section")
