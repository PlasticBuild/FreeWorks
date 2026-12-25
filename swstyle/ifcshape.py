# SPDX-License-Identifier: LGPL-2.1-or-later
"""The geometry of an IFC file: a solid as an exact IfcAdvancedBrep (IFC 4), or as triangles (IFC 4 and IFC 2x3).

Exact: planes, cylinders, lines, circles and ellipses are written as what they are, every other surface or curve as a
B-spline, which can be a cone, a ball or a ring exactly. (IFC 4 has words for a ball and a ring, but IfcOpenShell reads
those wrong, and with it FreeCAD and Blender.) An edge that two faces share is one edge in the file too."""
import FreeCAD as App


class Unwritable(Exception):
    """A shape the exact form has no words for; triangles are written instead."""


def _unit(v):
    if v.Length < 1e-12:
        raise Unwritable("a direction without a length")
    return App.Vector(v).normalize()


def _across(z):
    """Any direction square to z."""
    return _unit(z.cross(App.Vector(1, 0, 0) if abs(z.x) < 0.9 * z.Length else App.Vector(0, 1, 0)))


class _Same:
    """What was made for an edge or a corner, found again when another face comes to the same one."""

    def __init__(self, make):
        self.make, self.kept = make, {}

    def __call__(self, shape):
        near = self.kept.setdefault(shape.hashCode(), [])
        for other, made in near:
            if other.isSame(shape):
                return made
        near.append((shape, self.make(shape)))
        return near[-1][1]


class Writer:
    """Puts shapes into file. scale: how many of the file's units a millimetre is."""

    def __init__(self, file, scale):
        self.file, self.scale, self.new = file, scale, file.create_entity
        self.digits = 9 if scale >= 0.001 else 12

    # ---- small things
    def number(self, value):
        return round(value * self.scale, self.digits)

    def point(self, v):
        return self.new("IfcCartesianPoint", (self.number(v.x), self.number(v.y), self.number(v.z)))

    def direction(self, v):
        v = _unit(v)
        return self.new("IfcDirection", (round(v.x, 12), round(v.y, 12), round(v.z, 12)))

    def axes(self, at, z, x):
        return self.new("IfcAxis2Placement3D", self.point(at), self.direction(z), self.direction(x))

    def placement(self, p):
        """A placement that turns and moves, nothing else."""
        turn = p.Rotation
        return self.axes(p.Base, turn.multVec(App.Vector(0, 0, 1)), turn.multVec(App.Vector(1, 0, 0)))

    # ---- triangles
    def triangles(self, shape, tessellate):
        """shape's faces as triangles: (items, representation type)."""
        points, corners = tessellate(shape)
        if not corners:
            raise RuntimeError("a body has no triangles")
        closed = bool(shape.Solids)
        if self.file.schema != "IFC2X3":
            where = self.new("IfcCartesianPointList3D", [(self.number(p.x), self.number(p.y), self.number(p.z)) for p in points])
            faces = self.new("IfcTriangulatedFaceSet", where, None, closed, [tuple(i + 1 for i in t) for t in corners])
            return [faces], "Tessellation"
        where = [self.point(p) for p in points]
        faces = [self.new("IfcFace", [self.new("IfcFaceOuterBound", self.new("IfcPolyLoop", [where[i] for i in t]), True)])
                 for t in corners]
        if closed:
            return [self.new("IfcFacetedBrep", self.new("IfcClosedShell", faces))], "Brep"
        return [self.new("IfcShellBasedSurfaceModel", [self.new("IfcOpenShell", faces)])], "SurfaceModel"

    # ---- exact
    def exact(self, solid):
        """One solid as IfcAdvancedBrep. Unwritable when it holds something the exact form has no words for."""
        self.corner = _Same(lambda v: self.new("IfcVertexPoint", self.point(v.Point)))
        self.edge = _Same(self._edge)
        outer, inner = solid.OuterShell, []
        for shell in solid.Shells:
            if not shell.isSame(outer):
                inner.append(shell)
        shells = [self.new("IfcClosedShell", [self._face(f) for f in s.Faces]) for s in [outer] + inner]
        if inner:
            return self.new("IfcAdvancedBrepWithVoids", shells[0], shells[1:])
        return self.new("IfcAdvancedBrep", shells[0])

    def _edge(self, e):
        first, last = e.ParameterRange
        ends = [self.corner(e.firstVertex(False)), self.corner(e.lastVertex(False))]
        return self.new("IfcEdgeCurve", ends[0], ends[1], self._curve(e.Curve, first, last), True)

    def _curve(self, c, first, last):
        kind = c.TypeId
        if kind == "Part::GeomLine":
            return self.new("IfcLine", self.point(c.Location), self.new("IfcVector", self.direction(c.Direction), 1.0))
        if kind == "Part::GeomCircle":
            return self.new("IfcCircle", self.axes(c.Center, c.Axis, c.XAxis), self.number(c.Radius))
        if kind == "Part::GeomEllipse":
            return self.new("IfcEllipse", self.axes(c.Center, c.Axis, c.XAxis), self.number(c.MajorRadius),
                            self.number(c.MinorRadius))
        if kind != "Part::GeomBSplineCurve":
            c = c.toBSpline(first, last)
        else:
            c = c.copy()
            if c.isPeriodic():
                c.setNotPeriodic()
            if abs(first - c.FirstParameter) > 1e-9 or abs(last - c.LastParameter) > 1e-9:
                c.segment(first, last)
        return self._spline(c, [self.point(p) for p in c.getPoles()])

    def _spline(self, c, poles):
        what = (c.Degree, poles, "UNSPECIFIED", c.isClosed(), False, c.getMultiplicities(), c.getKnots(), "UNSPECIFIED")
        if c.isRational():
            return self.new("IfcRationalBSplineCurveWithKnots", *what, c.getWeights())
        return self.new("IfcBSplineCurveWithKnots", *what)

    def _surface(self, face):
        """(the surface in the file, a point on it, its own normal there)."""
        s = face.Surface
        kind = s.TypeId
        u0, u1, v0, v1 = face.ParameterRange
        u, v = u0 + 0.37 * (u1 - u0), v0 + 0.41 * (v1 - v0)
        p = s.value(u, v)
        if kind == "Part::GeomPlane":
            return self.new("IfcPlane", self.axes(s.Position, s.Axis, _across(s.Axis))), p, s.Axis
        if kind == "Part::GeomCylinder":
            zero, out = s.value(0, 0) - s.Center, p - s.Center      # zero: the surface's own seam
            where = self.axes(s.Center, s.Axis, zero - s.Axis * zero.dot(s.Axis))
            return self.new("IfcCylindricalSurface", where, self.number(s.Radius)), p, out - s.Axis * out.dot(s.Axis)
        if kind != "Part::GeomBSplineSurface":
            faces = face.copy(True, False).toNurbs().Faces      # with its mesh a lofted face comes out without a surface
            if len(faces) != 1 or faces[0].Surface.TypeId != "Part::GeomBSplineSurface":
                raise Unwritable(kind)
            s = faces[0].Surface
        s = s.copy()
        if s.isUPeriodic():
            s.setUNotPeriodic()
        if s.isVPeriodic():
            s.setVNotPeriodic()
        u, v = s.parameter(p)
        what = (s.UDegree, s.VDegree, [[self.point(q) for q in row] for row in s.getPoles()], "UNSPECIFIED", s.isUClosed(),
                s.isVClosed(), False, s.getUMultiplicities(), s.getVMultiplicities(), s.getUKnots(), s.getVKnots(),
                "UNSPECIFIED")
        if s.isURational() or s.isVRational():
            made = self.new("IfcRationalBSplineSurfaceWithKnots", *what, s.getWeights())
        else:
            made = self.new("IfcBSplineSurfaceWithKnots", *what)
        return made, s.value(u, v), s.normal(u, v)

    def _face(self, face):
        surface, p, own = self._surface(face)
        outward = face.normalAt(*face.Surface.parameter(p))
        turn = outward.dot(own)
        if abs(turn) < 1e-6 * own.Length:
            raise Unwritable("a face without a clear side")
        outer, bounds = face.OuterWire, []
        for wire in face.Wires:
            loop = self._loop(wire)
            if loop is not None:
                bounds.append(self.new("IfcFaceOuterBound" if wire.isSame(outer) else "IfcFaceBound", loop, True))
        if not bounds:
            raise Unwritable("a face without a border")
        return self.new("IfcAdvancedFace", bounds, surface, turn > 0)

    def _loop(self, wire):
        """The wire's edges one after the other. A seam is in it twice, there and back."""
        edges = wire.OrderedEdges
        if any(not any(e.isSame(o) for o in edges) for e in wire.Edges):
            raise Unwritable("a border in more than one piece")
        steps, ends = [], []
        for e in edges:
            if e.Degenerated:
                continue            # the top of a cone, the pole of a ball: a point, no line
            along = e.Orientation != "Reversed"
            a, b = self.corner(e.firstVertex(False)).id(), self.corner(e.lastVertex(False)).id()
            ends.append((a, b) if along else (b, a))
            steps.append(self.new("IfcOrientedEdge", None, None, self.edge(e), along))
        if any(ends[k - 1][1] != ends[k][0] for k in range(len(ends))):
            raise Unwritable("a border that does not close")
        return self.new("IfcEdgeLoop", steps) if steps else None
