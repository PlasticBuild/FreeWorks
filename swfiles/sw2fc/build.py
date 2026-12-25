# SPDX-License-Identifier: LGPL-2.1-or-later

# Written by Denis Joseph Barrow <barrow_dj@yahoo.com> with the help of Claude Code.
# If you find this project useful, please support it with a 10 euro tip
# via PayPal to barrow_dj@yahoo.com.

"""Rebuild Parasolid XT bodies as FreeCAD (OpenCASCADE) shapes.

Must run inside FreeCAD's Python (needs the FreeCAD and Part modules).
Output is in millimetres, as FreeCAD expects; Parasolid stores metres.
"""

import math

import FreeCAD
import Part

from . import threadturns
from . import xtgeom as G

V = FreeCAD.Vector
MM = 1000.0
TWO_PI = 2.0 * math.pi


class BuildError(RuntimeError):
    pass


def _v(p):
    return V(p[0] * MM, p[1] * MM, p[2] * MM)


def _d(p):
    return V(p[0], p[1], p[2])


def _placement_matrix(origin, z, x):
    """Matrix taking the canonical frame (origin, Z, X) onto the given one (mm)."""
    z = G.unit(z)
    x = G.unit(G.sub(x, G.mul(z, G.dot(x, z))))
    y = G.cross(z, x)
    o = _v(origin)
    return FreeCAD.Matrix(x[0], y[0], z[0], o.x,
                          x[1], y[1], z[1], o.y,
                          x[2], y[2], z[2], o.z,
                          0, 0, 0, 1)


def _start_point(e):
    """Start point of an edge, honouring its orientation."""
    if e.Orientation == "Reversed":
        return e.valueAt(e.LastParameter)
    return e.valueAt(e.FirstParameter)


class Log:
    def __init__(self, verbose=False):
        self.verbose = verbose
        self.warnings = []

    def warn(self, msg):
        self.warnings.append(msg)
        if self.verbose:
            FreeCAD.Console.PrintWarning("sw2fc: %s\n" % msg)

    def info(self, msg):
        if self.verbose:
            FreeCAD.Console.PrintMessage("sw2fc: %s\n" % msg)


class Builder:
    def __init__(self, transmit, log=None, sew_tolerance=0.01):
        self.t = transmit
        self.log = log or Log()
        self.sew_tol = sew_tolerance
        self._surf = {}
        self._edge = {}
        self._curve = {}
        self._edge_override = {}
        self._cylinder_seams = {}
        self._move_seams = False
        self._reach_vertices = False
        self._ready = {}                  # face index -> shape an earlier attempt already built
        self.appearances = []
        self.last_appearance = None
        self.stats = {"faces": 0, "failed_faces": 0, "approx_faces": 0}

    # ------------------------------------------------------------ topology
    def node(self, idx):
        return self.t[idx]

    def bodies(self):
        """BODY nodes that own at least one face, with their faces grouped by shell."""
        out = {}
        for f in self.t.of_type(14):
            shell = self.node(f["shell"]) or self.node(f.get("front_shell"))
            body = self.node(shell["body"]) if shell else None
            if body is None and shell is not None:
                region = self.node(shell["region"])
                body = self.node(region["body"]) if region else None
            key = body.index if body else 0
            out.setdefault(key, {}).setdefault(shell.index if shell else 0, []).append(f)
        result = []
        for bidx, shells in sorted(out.items()):
            body = self.node(bidx)
            result.append((body, [shells[k] for k in sorted(shells)]))
        return result

    def point_of(self, vertex_idx):
        vx = self.node(vertex_idx)
        if vx is None:
            return None
        pt = self.node(vx["point"])
        return pt["pvec"] if pt else None

    def loop_fins(self, loop):
        fins = []
        start = loop["fin"]
        f = start
        guard = 0
        while f:
            fins.append(self.node(f))
            f = self.node(f)["forward"]
            guard += 1
            if f == start or guard > 100000:
                break
        return fins

    def face_loops(self, face):
        loops = []
        li = face["loop"]
        guard = 0
        while li and guard < 100000:
            loop = self.node(li)
            loops.append(loop)
            li = loop["next"]
            guard += 1
        return loops

    # ------------------------------------------------------------ curves
    def edge_ends(self, edge):
        """(start_point, end_point) of an edge in metres, or (None, None) for a ring."""
        fin = self.node(edge["fin"])
        if fin is None:
            return None, None
        other = self.node(fin["other"])
        if fin["sense"] == "+":
            end = self.point_of(fin["vertex"])
            start = self.point_of(other["vertex"]) if other else None
        else:
            start = self.point_of(fin["vertex"])
            end = self.point_of(other["vertex"]) if other else None
        return start, end

    def edge_curve_node(self, edge):
        c = self.node(edge["curve"])
        if c is not None:
            return c, False
        fin = self.node(edge["fin"])
        seen = set()
        while fin is not None and fin.index not in seen:
            seen.add(fin.index)
            c = self.node(fin["curve"])
            if c is not None:
                return c, True
            fin = self.node(fin["other"])
        return None, False

    def edge_shape(self, edge_idx):
        """Shape of an EDGE, oriented from its start vertex to its end vertex."""
        if edge_idx in self._edge:
            return self._edge[edge_idx]
        edge = self.node(edge_idx)
        p0, p1 = self.edge_ends(edge)
        cnode, on_fin = self.edge_curve_node(edge)
        ring = p0 is None or p1 is None
        try:
            if cnode is None:
                if ring:
                    raise BuildError("edge %d has no curve and no vertices" % edge_idx)
                shape = Part.LineSegment(_v(p0), _v(p1)).toShape()
                self.log.warn("edge %d has no curve; using a straight line" % edge_idx)
            else:
                shape = self._make_edge(cnode, p0, p1, ring, on_fin)
                if self._reach_vertices:
                    shape = self._to_vertices(shape, p0, p1)
        except Exception as exc:
            if ring or p0 is None:
                raise
            self.log.warn("edge %d (%s): %s; using a straight line" % (
                edge_idx, cnode.name if cnode else "?", exc))
            shape = Part.LineSegment(_v(p0), _v(p1)).toShape()
        tol = 1e-4
        etol = edge.get("tolerance")
        if etol:
            tol = max(tol, etol * MM * 1.5)
        try:
            shape.fixTolerance(tol)
        except Exception:
            pass
        self._edge[edge_idx] = shape
        return shape

    @staticmethod
    def _to_vertices(shape, p0, p1):
        """A curve may stop a few um short of its vertex. Where a fillet runs out to a point that leaves several
        ends beside each other, and sewing drops an edge there; move the end of a fitted curve onto its vertex."""
        if p0 is None or p1 is None or shape.Curve.__class__.__name__ != "BSplineCurve":
            return shape
        ends = [_v(p0), _v(p1)]
        gap = max((_start_point(shape) - ends[0]).Length, (_start_point(shape.reversed()) - ends[1]).Length)
        if not 1e-4 < gap < 0.01:
            return shape
        turned = shape.Orientation == "Reversed"
        curve = shape.Curve.copy()
        if curve.isPeriodic() or (shape.FirstParameter, shape.LastParameter) != (curve.FirstParameter, curve.LastParameter):
            return shape
        curve.setPole(1, ends[turned])
        curve.setPole(curve.NbPoles, ends[not turned])
        moved = curve.toShape()
        return moved.reversed() if turned else moved

    def _make_edge(self, c, p0, p1, ring, on_fin):
        ty = c.type
        if not ring and p0 is not None and p1 is not None and ty in (133, 137):
            arc = self._blend_cross_arc(c, p0, p1)
            if arc is not None:
                return arc
        if ty == 30 and not ring:
            return Part.LineSegment(_v(p0), _v(p1)).toShape()
        if ty == 133:
            return self._trimmed_edge(c, p0, p1, ring)
        if ty in (31, 32, 134):
            g = self.exact_curve(c)
            return self._trim_exact(g, c["sense"], p0, p1, ring)
        if ty in (38, 137):
            pts, closed = self.sample_curve(c)
            return self._polyline_edge(pts, closed, c["sense"], p0, p1, ring)
        raise BuildError("unsupported curve type %s" % c.name)

    def exact_curve(self, c):
        if c.index in self._curve:
            return self._curve[c.index]
        ty = c.type
        if ty == 30:
            g = Part.Line(_v(c["pvec"]), _v(G.add(c["pvec"], c["direction"])))
        elif ty == 31:
            g = Part.Circle()
            g.Radius = c["radius"] * MM
            g.transform(_placement_matrix(c["centre"], c["normal"], c["x_axis"]))
        elif ty == 32:
            a, b = c["major_radius"] * MM, c["minor_radius"] * MM
            g = Part.Ellipse(V(a, 0, 0), V(0, b, 0), V(0, 0, 0))
            g.transform(_placement_matrix(c["centre"], c["normal"], c["x_axis"]))
        elif ty == 134:
            nb, nc = G.nurbs_curve(self.t, c)
            if nb.dim != 3:
                raise BuildError("expected a 3-D B-curve")
            poles, weights = nb.points_weights()
            g = Part.BSplineCurve()
            g.buildFromPolesMultsKnots([_v(p) for p in poles], nb.mults, nb.distinct,
                                       False, nb.p, weights if nb.rational else None)
        else:
            raise BuildError("no exact form for %s" % c.name)
        self._curve[c.index] = g
        return g

    def _trim_exact(self, g, sense, p0, p1, ring):
        periodic = g.isPeriodic() if hasattr(g, "isPeriodic") else False
        if not periodic:
            closed = (g.StartPoint - g.EndPoint).Length < 1e-6 if hasattr(g, "StartPoint") else False
        else:
            closed = True
        if ring:
            e = g.toShape(g.FirstParameter, g.LastParameter)
            return e.reversed() if sense == "-" else e
        u0 = g.parameter(_v(p0))
        u1 = g.parameter(_v(p1))
        same = G.dist(p0, p1) < 1e-9
        if sense == "-":
            a, b = u1, u0
        else:
            a, b = u0, u1
        if periodic:
            period = g.period() if hasattr(g, "period") else TWO_PI
            while b <= a + 1e-12:
                b += period
            if same:
                b = a + period
        else:
            if same and closed:
                a, b = g.FirstParameter, g.LastParameter
            elif b < a:
                a, b = b, a
        e = g.toShape(a, b)
        return e.reversed() if sense == "-" else e

    def _blend_cross_arc(self, c, p0, p1):
        """Edge running straight across a rolling-ball blend: an SP_CURVE at
        constant u on a BLENDED_EDGE surface, from one support to the other.
        The blend's cross-section is a circular arc of the blend radius around
        the ball centre, which lies one radius along a support's normal from
        the edge's ends. Returns None when the curve is not such an edge (the
        caller then uses its general method)."""
        sp = self.node(c["basis_curve"]) if c.type == 133 else c
        if sp is None or sp.type != 137:
            return None
        blend = self.node(sp["surface"])
        if blend is None or blend.type != 56:
            return None
        try:
            nb, _ = G.nurbs_curve(self.t, self.node(sp["b_curve"]))
            r = blend["range"]
            radius = abs(r[0] or r[1]) * MM
            # u is distance along the spine (metres): near-constant means the
            # curve runs across the blend, not along it
            us = [nb.eval(nb.t0 + (nb.t1 - nb.t0) * k / 4.0)[0] for k in range(5)]
            if max(us) - min(us) > 0.05 * radius / MM:
                return None
            a, b = _v(p0), _v(p1)
            chord = (b - a).Length
            if radius <= 0 or chord < 1e-7 or chord > 2 * radius * 0.999:
                return None
            tol = 0.02 * radius
            centres = []
            for si in blend["surface"]:
                support = self.node(si)
                if support is None or support.type in (56, 59, 120):
                    continue
                g, _ = self.surface(support)
                for p, other in ((a, b), (b, a)):
                    u, v = g.parameter(p)
                    if (g.value(u, v) - p).Length > tol:
                        continue                  # this end is not on this support
                    n = g.normal(u, v)
                    for sgn in (1.0, -1.0):
                        q = p + n * (sgn * radius)
                        if abs((other - q).Length - radius) < tol:
                            centres.append(q)
            if not centres:
                return None
            centre = centres[0]
            if any((q - centre).Length > tol for q in centres):
                return None                       # ambiguous: leave it to the fallback
            mid = (a + b) * 0.5 - centre
            if mid.Length < 1e-9:
                return None
            mid.normalize()
            return Part.Arc(a, centre + mid * radius, b).toShape()
        except Exception:
            return None

    def _trimmed_edge(self, c, p0, p1, ring):
        basis = self.node(c["basis_curve"])
        s0, s1 = c["parm_1"], c["parm_2"]
        if basis.type == 30:
            a, b = _v(G.curve_eval(self.t, basis, s0)), _v(G.curve_eval(self.t, basis, s1))
            e = Part.LineSegment(a, b).toShape()
        elif basis.type in (31, 32, 134):
            g = self.exact_curve(basis)
            lo, hi = (s0, s1) if s0 <= s1 else (s1, s0)
            if basis.type in (31, 32):
                e = g.toShape(lo, hi)
            else:
                e = g.toShape(max(lo, g.FirstParameter), min(hi, g.LastParameter))
            if s1 < s0:
                e = e.reversed()
        elif basis.type in (38, 137):
            # Trim the sampled basis by the trimmed curve's end points; the basis sense
            # says which way the trimmed portion runs along it.
            e = self._iso_edge(c, basis) if not ring and p0 is not None else None
            if e is not None:
                return e if (_start_point(e) - _v(p0)).Length < (_start_point(e) - _v(p1)).Length else e.reversed()
            pts, closed = self.sample_curve(basis)
            q0, q1 = tuple(c["point_1"]), tuple(c["point_2"])
            e = self._polyline_edge(pts, closed, basis["sense"], q0, q1, False)
        else:
            n = self._sample_count(basis)
            pts = [G.curve_eval(self.t, basis, s0 + (s1 - s0) * i / (n - 1)) for i in range(n)]
            e = self._interp_edge([_v(p) for p in pts], False)
        if ring or p0 is None:
            return e
        # orient start -> end
        sp = _start_point(e)
        if (sp - _v(p0)).Length > (sp - _v(p1)).Length:
            e = e.reversed()
        return e

    def _iso_edge(self, c, basis):
        """The exact edge where the trimmed curve `c` runs along a parameter line of a B-surface, or None. Stored as
        two points in the surface's parameters, however many turns the surface has (the thread of AX-003)."""
        surf = self.node(basis["surface"]) if basis.type == 137 else None
        if surf is None or surf.type != 124:
            return None
        nb, _ = G.nurbs_curve(self.t, self.node(basis["b_curve"]))
        s0, s1 = c["parm_1"], c["parm_2"]
        uv = [nb.eval(s0 + (s1 - s0) * k / 8.0) for k in range(9)]
        g = self.surface(surf)[0]
        for fixed, along, iso in ((0, 1, "uIso"), (1, 0, "vIso")):
            run = [p[along] for p in uv]
            if (max(p[fixed] for p in uv) - min(p[fixed] for p in uv) > 1e-12
                    or sorted(run) not in (run, run[::-1]) or run[0] == run[-1]):
                continue
            line = getattr(g, iso)(uv[0][fixed])
            lo, hi = max(min(run), line.FirstParameter), min(max(run), line.LastParameter)
            ends = [_v(c["point_1"]), _v(c["point_2"])]
            if run[0] > run[-1]:
                ends.reverse()
            if hi > lo and (line.value(lo) - ends[0]).Length < 1e-4 and (line.value(hi) - ends[1]).Length < 1e-4:
                return line.toShape(lo, hi)
        return None

    # ------------------------------------------------------------ sampled curves
    def _sample_count(self, c):
        try:
            if c.type == 137:
                nb, _ = G.nurbs_curve(self.t, self.node(c["b_curve"]))
                spans = len(nb.distinct) - 1
                surf = self.node(c["surface"])
                if surf.type == 124:                        # a straight line there can cross many patches
                    ends = nb.eval(nb.t0), nb.eval(nb.t1)
                    ns = G.nurbs_surface(self.t, surf)[0]
                    for k, knots in enumerate((ns.uknots, ns.vknots)):
                        lo, hi = sorted(p[k] for p in ends)
                        spans = max(spans, sum(1 for x in knots if lo < x < hi) + 1)
                return max(24, spans * 8 + 1)
            if c.type == 134:
                nb, _ = G.nurbs_curve(self.t, c)
                return max(24, (len(nb.distinct) - 1) * 8 + 1)
        except Exception:
            pass
        return 48

    def sample_curve(self, c):
        """Ordered points (metres) along a curve in its natural direction, and closed flag."""
        ty = c.type
        if ty == 38:
            chart = self.node(c["chart"])
            pts = [tuple(h) for h in chart["hvec"] if h]
            start, end = self.node(c["start"]), self.node(c["end"])
            if start is not None and start["type"] == "T" and start["hvec"]:
                pts.insert(0, tuple(start["hvec"][0]))
            if end is not None and end["type"] == "T" and end["hvec"]:
                pts.append(tuple(end["hvec"][0]))
            dedup = [pts[0]]
            for p in pts[1:]:
                if G.dist(p, dedup[-1]) > 1e-12:
                    dedup.append(p)
            closed = len(dedup) > 2 and G.dist(dedup[0], dedup[-1]) < 1e-9
            if closed:
                dedup = dedup[:-1]
            if start is not None and start["type"] == "H":
                closed = True
            key = ("ix", c.index)
            if key not in self._curve:
                try:
                    self._curve[key] = self._refine_intersection(c, dedup, closed)
                except Exception as exc:
                    self.log.warn("intersection %d: refinement failed (%s); using chart" % (
                        c["node_id"], exc))
                    self._curve[key] = dedup
            return self._curve[key], closed
        if ty == 137:
            nb, nc = G.nurbs_curve(self.t, self.node(c["b_curve"]))
            n = self._sample_count(c)
            surf = self.node(c["surface"])
            pts = []
            for i in range(n):
                s = nb.t0 + (nb.t1 - nb.t0) * i / (n - 1)
                uv = nb.eval(s)
                pts.append(G.surface_eval(self.t, surf, uv[0], uv[1]))
            closed = G.dist(pts[0], pts[-1]) < 1e-9
            if closed:
                pts = pts[:-1]
            return pts, closed
        raise BuildError("cannot sample %s" % c.name)

    def _refine_intersection(self, c, pts, closed, per_segment=8):
        """Densify an intersection chart and snap every point onto both surfaces.

        The chart is only a coarse polyline; Parasolid recomputes the exact curve
        on demand, so we do the same with a Newton iteration on the two surfaces.
        """
        snodes = [self.node(i) for i in c["surface"]]
        bounds = [s for s in snodes if s is not None and s.type == 59]
        if bounds:
            try:
                return self._blend_boundary_points(bounds[0], pts, closed)
            except Exception as exc:
                self.log.info("blend boundary %d: %s" % (c["node_id"], exc))
        if not any(s is None for s in snodes) and any(self._rolled(s) for s in snodes):
            try:
                return self._on_rolled_surface(snodes, pts, closed)
            except Exception as exc:
                self.log.info("intersection %d on a blend: %s" % (c["node_id"], exc))
        if any(s is None or s.type in (56, 59, 120) for s in snodes):
            # blend / construction surfaces: just keep the chart on the real one
            real = [s for s in snodes if s is not None and s.type not in (56, 59, 120)]
            if not real:
                return pts
            g, _ = self.surface(real[0])
            out = []
            for p in pts:
                u, v = g.parameter(_v(p))
                q = g.value(u, v)
                out.append((q.x / MM, q.y / MM, q.z / MM))
            return out
        touches = [self._touching(self.surface(s)[0]) for s in snodes]
        found = self._snapped(touches[0], touches[1], pts, closed, per_segment)
        off = [G.dist(found[min(i * per_segment, len(found) - 1)], p) * MM > 1e-3 for i, p in enumerate(pts)]
        if any(off) and not closed:
            return self._past_patches(found, pts, off, touches, per_segment)
        return found

    @staticmethod
    def _past_patches(found, pts, off, touches, per_segment):
        """An intersection whose chart runs on past the end of a surface's stored patch. Parasolid extends the
        surface there; moved onto the patch, the exact chart points `off` end up elsewhere (MODEL 222: a fillet's
        spine bent 1.8 mm aside). There the curve goes smoothly through the exact points instead, from the last
        points that do lie on both patches."""
        at = [0.0]
        for a, b in zip(pts, pts[1:]):
            at.append(at[-1] + G.dist(a, b) * MM)
        kept, out = [], []
        for i in range(len(pts)):
            for k in range(per_segment if i + 1 < len(pts) else 1):
                here = at[i] + (at[i + 1] - at[i]) * k / float(per_segment) if k else at[i]
                q = found[i * per_segment + k]
                if k == 0:
                    q = pts[i] if off[i] else q
                elif ((off[i] or off[i + 1])
                      and any((touch(_v(q))[0] - _v(q)).Length > 1e-4 for touch in touches)):
                    q = None
                if q is not None:
                    kept.append((here, _v(q)))
                out.append((here, q))
        curve = Part.BSplineCurve()
        curve.interpolate(Points=[q for _here, q in kept], Parameters=[here for here, _q in kept])
        return [q or tuple(x / MM for x in curve.value(here)) for here, q in out]

    def _snapped(self, touch1, touch2, pts, closed, per_segment):
        """The chart with `per_segment` points a segment, each moved onto both surfaces."""
        n = len(pts)
        segs = n if closed else n - 1
        dense = []
        for i in range(segs):
            a, b = pts[i], pts[(i + 1) % n]
            for k in range(per_segment):
                dense.append(G.add(a, G.mul(G.sub(b, a), k / float(per_segment))))
        if not closed:
            dense.append(pts[-1])
        out = []
        for k, p in enumerate(dense):
            # keep chart vertices' tangent direction for the Newton constraint
            i = min(len(dense) - 2, k) if len(dense) > 1 else 0
            j = i + 1 if len(dense) > 1 else 0
            tdir = _d(G.sub(dense[j], dense[i])) if j != i else V(1, 0, 0)
            out.append(self._snap(touch1, touch2, _v(p), tdir))
        return [(q.x / MM, q.y / MM, q.z / MM) for q in out]

    @staticmethod
    def _touching(g):
        """x -> (nearest point, normal there) on a Part surface."""
        def touch(x):
            u, v = g.parameter(x)
            return g.value(u, v), g.normal(u, v)
        return touch

    def _rolled(self, s):
        """The rolling-ball blend this surface is, or is an offset of; None for any other surface."""
        while s is not None and s.type == 60:
            s = self.node(s["surface"])
        return s if s is not None and s.type == 56 and (s["range"][0] or s["range"][1]) else None

    def _spine_curve(self, blend):
        key = ("spine", blend.index)
        if key not in self._curve:
            self._curve[key] = self._full_curve(self.node(blend["spine"]))
        return self._curve[key]

    def _on_rolled_surface(self, snodes, pts, closed):
        """An intersection curve with a rolling-ball blend, or with an offset of one (the spine of a second
        fillet that rolls on the first). Every point of such a surface is equally far from the first ball's
        spine, so that distance is all the curve has to keep; the chart's few exact points give it."""
        touches = []
        for s in snodes:
            blend = self._rolled(s)
            if blend is None:
                touches.append(self._touching(self.surface(s)[0]))
                continue
            spine = self._spine_curve(blend)
            reach = [(p - spine.value(spine.parameter(p))).Length for p in map(_v, pts)]
            if max(reach) - min(reach) > 0.005:
                raise BuildError("the chart is not at one distance from the spine")
            radius = sum(reach) / len(reach)

            def touch(x, spine=spine, radius=radius):
                foot = spine.value(spine.parameter(x))
                out = x - foot
                if out.Length < 1e-9:
                    raise BuildError("on the spine")
                out.normalize()
                return foot + out * radius, out
            touches.append(touch)
        segments = len(pts) if closed else len(pts) - 1
        found = self._snapped(touches[0], touches[1], pts, closed, max(8, 24 // segments))
        for p in map(_v, found):              # two nearly tangent surfaces can send a point far along both
            if any((touch(p)[0] - p).Length > 1e-3 for touch in touches):
                raise BuildError("a point did not reach both surfaces")
        return found

    def _contact(self, support, g, c, radius):
        """Where a ball of `radius` mm centred at `c` (metres) touches a support surface, in metres. On another
        blend that is on the line to the nearest point of its spine, however far its patch reaches."""
        blend = support if support.type == 56 and (support["range"][0] or support["range"][1]) else None
        if blend is None:
            return self._foot(g, _v(c))
        spine = self._spine_curve(blend)
        centre = _v(c)
        foot = spine.value(spine.parameter(centre))
        line = foot - centre
        if line.Length < 1e-9:
            return self._foot(g, centre)
        line.normalize()
        own = abs(blend["range"][0] or blend["range"][1]) * MM
        q = min((centre + line * radius, centre - line * radius), key=lambda w: abs((w - foot).Length - own))
        return (q.x / MM, q.y / MM, q.z / MM)

    def _blend_boundary_points(self, bb, chart, closed):
        """Exact boundary of a rolling-ball blend: where the ball touches the
        support surface, i.e. the foot of each spine point on that surface."""
        blend = self.node(bb["blend"])
        support = self.node(blend["surface"][1 - int(bb["boundary"])])
        r = blend["range"]
        if not (r[0] or r[1]) or support.type == 56 and self._rolled(support) is None:
            raise BuildError("unsupported support for blend boundary")
        g = self.surface(support)[0] if support.type != 56 else None
        spine = self.node(blend["spine"])
        if spine.type in (38, 137):
            spts, sclosed = self.sample_curve(spine)
        elif spine.type in (31, 32):
            spts, sclosed = [G.curve_eval(self.t, spine, TWO_PI * i / 180.0) for i in range(180)], True
        else:
            raise BuildError("spine type %s" % spine.name)
        feet = [self._contact(support, g, p, abs(r[0] or r[1]) * MM) for p in spts]
        # keep only the stretch covered by the chart, in chart order
        i0 = min(range(len(feet)), key=lambda i: G.dist(feet[i], chart[0]))
        i1 = min(range(len(feet)), key=lambda i: G.dist(feet[i], chart[-1]))
        if closed:
            k = i0
            out = []
            step = 1
            # walk the way the chart goes
            if len(chart) > 1:
                ahead = min(range(len(feet)), key=lambda i: G.dist(feet[i], chart[1]))
                if (ahead - i0) % len(feet) > len(feet) // 2:
                    step = -1
            for _ in range(len(feet)):
                out.append(feet[k])
                k = (k + step) % len(feet)
            return out
        lo, hi = (i0, i1) if i0 <= i1 else (i1, i0)
        seg = feet[max(0, lo - 1):hi + 2]
        if i0 > i1:
            seg.reverse()
        if sclosed and len(chart) > 2:
            # both ways round join the ends; the chart's inner points say which one the edge takes
            n = len(feet)
            other = [feet[k % n] for k in range(hi - 1, lo + n + 2)]
            if i0 <= i1:
                other.reverse()

            def astray(way):
                return max(min(G.dist(p, q) for q in way) for p in chart[1:-1])
            if astray(other) < astray(seg):
                seg = other
        if len(seg) < 2:
            raise BuildError("boundary too short")
        # the chart ends are exact limits of the curve
        first, last = chart[0], chart[-1]
        inner = [q for q in seg[1:-1] if G.dist(q, first) > 2e-6 and G.dist(q, last) > 2e-6]   # 2 um: no room to turn
        return self._no_fold_back([first] + inner + [last])

    @staticmethod
    def _no_fold_back(seg):
        """Drop feet next to an end that lie beyond it. The spine is sampled coarsely, so the nearest foot to a
        chart end can sit outside the edge; replacing only the end point then leaves a hook that doubles back
        (base plate.sldprt: a 1.2 mm blend edge built 1.8 mm long) and the faces on either side no longer sew."""
        seg = list(seg)
        while len(seg) > 2 and G.dot(G.sub(seg[1], seg[0]), G.sub(seg[2], seg[1])) < 0:
            del seg[1]
        while len(seg) > 2 and G.dot(G.sub(seg[-2], seg[-3]), G.sub(seg[-1], seg[-2])) < 0:
            del seg[-2]
        return seg

    @staticmethod
    def _snap(touch1, touch2, q, tdir, iters=12):
        """Newton step onto the intersection of two surfaces (see _touching), staying in the plane
        through q normal to the curve direction."""
        x = FreeCAD.Vector(q)
        for _ in range(iters):
            p1, n1 = touch1(x)
            p2, n2 = touch2(x)
            t = n1.cross(n2)
            if t.Length < 1e-9:
                # tangent surfaces: settle for the midpoint of the two projections
                return (p1 + p2) * 0.5
            if t.dot(tdir) < 0:
                t = t * -1
            # solve n1.y = n1.p1, n2.y = n2.p2, t.y = t.x
            rhs = (n1.dot(p1), n2.dot(p2), t.dot(x))
            det = n1.dot(n2.cross(t))
            y = (n2.cross(t) * rhs[0] + t.cross(n1) * rhs[1] + n1.cross(n2) * rhs[2]) * (1.0 / det)
            step = (y - x).Length
            x = y
            if step < 1e-10:
                break
        return x

    @staticmethod
    def _locate(pts, closed, p):
        """Fractional index of the point on the polyline closest to p."""
        best = (float("inf"), 0.0)
        n = len(pts)
        segs = n if closed else n - 1
        for i in range(segs):
            a, b = pts[i], pts[(i + 1) % n]
            ab = G.sub(b, a)
            l2 = G.dot(ab, ab)
            s = 0.0 if l2 == 0 else max(0.0, min(1.0, G.dot(G.sub(p, a), ab) / l2))
            q = G.add(a, G.mul(ab, s))
            d = G.dist(p, q)
            if d < best[0]:
                best = (d, i + s)
        return best[1]

    def _interp_edge(self, vpts, periodic):
        clean = [vpts[0]]
        for p in vpts[1:]:
            if (p - clean[-1]).Length > 1e-7:
                clean.append(p)
        if periodic and len(clean) > 2 and (clean[0] - clean[-1]).Length < 1e-7:
            clean = clean[:-1]
        if len(clean) < 2:
            raise BuildError("degenerate sampled curve")
        if len(clean) == 2 and not periodic:
            return Part.LineSegment(clean[0], clean[1]).toShape()
        bs = Part.BSplineCurve()
        bs.interpolate(clean, PeriodicFlag=periodic)
        return bs.toShape()

    def _polyline_edge(self, pts, closed, sense, p0, p1, ring):
        n = len(pts)
        if ring:
            vpts = [_v(p) for p in pts]
            e = self._interp_edge(vpts, closed)
            return e.reversed() if sense == "-" else e
        s0 = self._locate(pts, closed, p0)
        s1 = self._locate(pts, closed, p1)
        same = G.dist(p0, p1) < 1e-9
        if sense == "-":
            a, b, pa, pb = s1, s0, p1, p0
        else:
            a, b, pa, pb = s0, s1, p0, p1
        if closed:
            # _locate can put a point at the seam at either 0 or n; take both
            # ends modulo n so a closed curve trimmed at one point (point_1 ==
            # point_2) runs once round, not twice (ValveTransparentPart2 thread)
            a, b = a % n, b % n
            if b <= a + 1e-9 or same:
                b = a + n if same else b + n
        elif b < a:
            a, b, pa, pb = b, a, pb, pa
        inner = []
        k = int(math.floor(a)) + 1
        while k < b - 1e-6:
            inner.append(pts[k % n])
            k += 1
        seq = [pa] + inner + [pb]
        e = self._interp_edge([_v(p) for p in seq], False)
        return e.reversed() if sense == "-" else e

    # ------------------------------------------------------------ surfaces
    def surface(self, s):
        """(Part surface, flip) where flip says the OCC normal opposes the XT natural normal."""
        if s.index in self._surf:
            return self._surf[s.index]
        res = self._make_surface(s)
        self._surf[s.index] = res
        return res

    def _make_surface(self, s):
        ty = s.type
        if ty == 50:
            g = Part.Plane()
            g.transform(_placement_matrix(s["pvec"], s["normal"], s["x_axis"]))
            return g, False
        if ty == 51:
            g = Part.Cylinder()
            g.Radius = s["radius"] * MM
            g.transform(_placement_matrix(s["pvec"], s["axis"], self._cylinder_seams.get(s.index, s["x_axis"])))
            return g, False
        if ty == 52:
            sin_a, cos_a = s["sin_half_angle"], s["cos_half_angle"]
            r = s["radius"]
            a = s["axis"]
            tan_a = sin_a / cos_a
            # The radius grows along +axis (see xtgeom.surface_eval).
            h = max(r, 1e-3)
            p1 = s["pvec"]
            p2 = G.add(p1, G.mul(a, h))
            r2 = r + h * tan_a
            if r2 <= 0:
                raise BuildError("degenerate cone")
            g = Part.Cone(_v(p1), _v(p2), r * MM, r2 * MM)
            return g, None
        if ty == 53:
            g = Part.Sphere()
            g.Radius = s["radius"] * MM
            g.transform(_placement_matrix(s["centre"], s["axis"], s["x_axis"]))
            return g, False
        if ty == 54 and abs(s["major_radius"]) <= s["minor_radius"] * (1 + 1e-12):
            # apple / lemon / osculating torus: OCC's Toroid refuses minor >= major,
            # so revolve the tube circle about the axis instead (same surface).
            a, x = s["axis"], s["x_axis"]
            ring = G.add(s["centre"], G.mul(x, s["major_radius"]))
            tube = Part.Circle()
            tube.Radius = s["minor_radius"] * MM
            tube.transform(_placement_matrix(ring, G.cross(a, x), x))
            g = Part.SurfaceOfRevolution(tube, _v(s["centre"]), _d(a))
            return g, None
        if ty == 54:
            g = Part.Toroid()
            major, minor = abs(s["major_radius"]) * MM, s["minor_radius"] * MM
            # OCC checks major > minor on every assignment: a small torus (a 0.25 mm
            # fillet rolled round a 0.5 mm radius) must get its minor radius first,
            # or setting the major one below the default minor radius fails
            if major <= g.MinorRadius:
                g.MinorRadius = minor
                g.MajorRadius = major
            else:
                g.MajorRadius = major
                g.MinorRadius = minor
            g.transform(_placement_matrix(s["centre"], s["axis"], s["x_axis"]))
            return g, False
        if ty == 124:
            ns, raw = G.nurbs_surface(self.t, s)
            poles, weights = ns.poles_weights()
            g = Part.BSplineSurface()
            g.buildFromPolesMultsKnots(
                [[_v(p) for p in row] for row in poles],
                ns.umult, ns.vmult, ns.uknots, ns.vknots,
                False, False, ns.pu, ns.pv,
                weights if ns.rational else None)
            self._periodic_surface(s, g)
            return g, False
        if ty == 67:
            sec = self.node(s["section"])
            curve = self._full_curve(sec)
            g = Part.SurfaceOfExtrusion(curve, _d(s["sweep"]))
            return g, False
        if ty == 68:
            prof = self.node(s["profile"])
            ball = self._spun_sphere(s, prof)
            if ball is not None:
                return ball
            curve = self._full_curve(prof)
            g = Part.SurfaceOfRevolution(curve, _v(s["base"]), _d(s["axis"]))
            return g, True
        if ty == 60:
            base = self.node(s["surface"])
            bg, bflip = self.surface(base)
            if bflip is None:
                bflip = False
            off = s["offset"] * MM
            if base["sense"] == "-":
                off = -off
            if bflip:
                off = -off
            g = Part.OffsetSurface(bg, off)
            return g, bflip
        raise BuildError("unsupported surface type %s" % s.name)

    def _spun_sphere(self, s, prof):
        """(Sphere, flip) for half a circle spun about its own diameter, or None.

        Spinning the whole circle, as _full_curve would, covers the ball twice: every point has two
        parameters, and a dome between two loops (a cross-recessed screw head) keeps the wrong part."""
        lo, hi = s["start_param"], s["end_param"]
        if prof is None or prof.type != 31 or lo is None or hi is None or not 0 < hi - lo < math.pi + 1e-6:
            return None
        axis = G.unit(s["axis"])
        off = G.sub(prof["centre"], s["base"])
        off = G.sub(off, G.mul(axis, G.dot(off, axis)))
        if G.norm(off) > 1e-9 or abs(G.dot(prof["normal"], axis)) > 1e-9:
            return None                   # the centre is off the axis: a torus or a lemon
        g = Part.Sphere()
        g.Radius = prof["radius"] * MM
        g.transform(_placement_matrix(prof["centre"], axis, prof["normal"]))
        middle = 0.5 * (lo + hi)
        outward = G.sub(G.curve_eval(self.t, prof, middle), prof["centre"])
        return g, G.dot(G.surface_normal(self.t, s, middle, 0.0), outward) < 0

    def _periodic_surface(self, s, g):
        """Parasolid marks a closed B-surface direction periodic (a loft round a closed profile). Built as a plain
        B-spline it is closed but has no seam, and a face bounded by two closed edges on it comes out empty; as a
        periodic surface OpenCASCADE puts the seam in itself, as it does for a cylinder."""
        try:
            nurbs = self.node(s["nurbs"])
        except Exception:
            return
        if nurbs is None:
            return
        for flag, closed, make in (("u_periodic", g.isUClosed, g.setUPeriodic),
                                   ("v_periodic", g.isVClosed, g.setVPeriodic)):
            if str(nurbs.f.get(flag)) == "True" and closed():
                try:
                    make()
                except Exception:
                    pass

    def _full_curve(self, c):
        """A Part curve covering the whole extent of a curve node (for sweeps)."""
        if c.type in (30, 31, 32, 134):
            return self.exact_curve(c)
        if c.type == 133:
            return self._full_curve(self.node(c["basis_curve"]))
        pts, closed = self.sample_curve(c)
        bs = Part.BSplineCurve()
        bs.interpolate([_v(p) for p in pts], PeriodicFlag=closed)
        return bs

    def _orientation_flip(self, s, g, flip, face):
        """Resolve flip numerically for surfaces whose convention is not fixed."""
        if flip is not None and s.type != 52:
            return flip
        # Sample points on the face boundary (edge midpoints avoid cone apexes).
        cands = []
        for loop in self.face_loops(face):
            for fin in self.loop_fins(loop):
                if fin.get("edge"):
                    try:
                        e = self.edge_shape(fin["edge"])
                        m = e.valueAt(0.5 * (e.FirstParameter + e.LastParameter))
                        cands.append((m.x / MM, m.y / MM, m.z / MM))
                    except Exception:
                        pass
        if s.type == 52:
            apex_t = s["radius"] * s["cos_half_angle"] / s["sin_half_angle"] if s["sin_half_angle"] else 0
            h = max(abs(apex_t), 1e-3)
            cands.append(G.surface_eval(self.t, s, 0.3, -apex_t + h if s["radius"] == 0 else 0.0))
        for p in cands:
            try:
                xt_n = G.analytic_normal_at(s, p)
            except G.GeomError:
                continue
            if xt_n is None:
                return False
            u, v = g.parameter(_v(p))
            try:
                on = g.normal(u, v)
            except Exception:
                continue
            if on.Length < 1e-12:
                continue
            return (on.x * xt_n[0] + on.y * xt_n[1] + on.z * xt_n[2]) < 0
        raise BuildError("could not determine surface orientation")

    # ------------------------------------------------------------ faces
    def face_shape(self, face):
        snode = self.node(face["surface"])
        if snode is None:
            raise BuildError("face %d has no surface" % face["node_id"])
        approx = False
        if snode.type == 56:
            try:
                # u follows the spine, v runs from support 0 to support 1, as in
                # Parasolid; a negative spine sense swaps the v direction.
                g = self._support_surface(snode, face) if snode["range"][0] or snode["range"][1] \
                    else None
                if g is None or not hasattr(g, "isUPeriodic"):
                    raise BuildError("degenerate blend")
                flip = self.node(snode["spine"])["sense"] == "-"
            except Exception as exc:
                self.log.warn("blend face %d: %s; using a filled surface" % (face["node_id"], exc))
                g, flip = self._filled_surface(face), None
                approx = True
        elif snode.type in (59, 120):
            g, flip = self.approx_surface(face, snode), None
            approx = True
        else:
            g, flip = self.surface(snode)
            flip = self._orientation_flip(snode, g, flip, face)
            if self._move_seams and snode.type in (51, 52):
                g = self._clear_seam(g, face)
        reverse = (face["sense"] == "-") ^ (snode["sense"] == "-") ^ bool(flip)
        wires = []
        loop_edges = []
        poles = []
        for loop in self.face_loops(face):
            fins = [f for f in self.loop_fins(loop) if f.get("edge")]
            if not fins:
                for f in self.loop_fins(loop):
                    if f.get("vertex"):
                        poles.append(self.point_of(f["vertex"]))
                continue
            edges = []
            for fin in fins:
                pieces = self._edge_override.get(fin["edge"])
                if pieces is None:
                    pieces = [self.edge_shape(fin["edge"])]
                if fin["sense"] == "+":
                    edges.extend(pieces)
                else:
                    edges.extend(pc.reversed() for pc in reversed(pieces))
            loop_edges.append(edges)
            try:
                w = Part.Wire(edges)
            except Exception:
                w = None                  # edges do not touch exactly
            if w is None or not w.isClosed():
                w = self._close_wire(edges)
            wires.append(w.reversed() if reverse and not approx else w)
        hairline = self._hairline_face(loop_edges) if not approx else None
        if hairline is not None:
            u, v = (0.5 * sum(hairline.ParameterRange[i:i + 2]) for i in (0, 2))
            across = g.normal(*g.parameter(hairline.valueAt(u, v))) * (-1 if reverse else 1)
            if hairline.normalAt(u, v).dot(across) < 0:
                hairline.reverse()
            return hairline
        if not wires:
            f = g.toShape()
        else:
            if poles and not approx and len(loop_edges) == 1 and len(poles) == 1 \
                    and g.__class__.__name__ == "SurfaceOfRevolution":
                # a cap of an apple torus (piston crown, 1.Piston): one circle and the pole on the axis. Bounding
                # the whole revolved surface by the circle keeps the outer strips; the cap runs from the circle
                # to the pole.
                cap = self._revolution_cap(g, loop_edges[0], poles[0])
                if cap is not None:
                    self.log.info("face %d built as a revolution cap" % face["node_id"])
                    if reverse:
                        cap.reverse()
                    return cap
            before = self._tolerances(wires)
            f = self._bounded_face(g, wires)
            n_expected = sum(len(x) for x in loop_edges)
            if snode.type in (51, 52):
                f = self._seam_at_zero(g, f, wires)
            if snode.type == 54 and g.__class__.__name__ == "SurfaceOfRevolution":
                f = self._pointed_face(g, f, wires, before)
            if snode.type == 50 and not f.isValid():
                parted = self._parted_loops(g, loop_edges, reverse)
                if parted is not None and self._face_ok(parted, n_expected) and parted.isValid():
                    f = parted
            if (not approx and f.Area < 0 and not self._face_ok(f, n_expected)
                    and self._edges_on_face(f, 0.1)):
                # Boundary runs the wrong way round this surface (seen on
                # B-splines whose parameter direction disagrees with the XT
                # normal). Reversing it is far cheaper than _split_face below,
                # which would cut out the same piece. Only safe when the
                # boundary lies on the surface: edges that stray from it
                # (approximated blend edges, on shoe soles and tyre rims)
                # sweep out extra surface, and need _split_face.
                f_rev = self._bounded_face(g, [w.reversed() for w in wires])
                if self._face_ok(f_rev, n_expected):
                    f = f_rev
                    if snode.type == 56:
                        reverse = not reverse     # a loop runs round its material: it knows the side better
            if not approx and g.__class__.__name__ == "BSplineSurface" and (
                    not self._face_ok(f, n_expected)
                    or self._stray_edges(g, f, [e for le in loop_edges for e in le])):
                # A periodic B-surface (a loft round a circle) bounded by its two end circles: ShapeFix can join the
                # seam to a point off the boundary, and splitting keeps a strip past it (SyringePart1). The face is
                # the band of surface between the two iso lines.
                band = self._iso_band(g, loop_edges)
                if band is not None and self._face_ok(band, n_expected):
                    self.log.info("face %d built as an iso band" % face["node_id"])
                    if reverse:
                        band.reverse()
                    return band
            if snode.type == 56 and not approx and not self._fits(f, n_expected):
                wide = self._widened_face(face, snode, wires, f, n_expected, before)
                if wide is not None:
                    g, f, turned = wide
                    reverse ^= turned
            if not approx and not self._face_ok(f, n_expected):
                # Cut the surface with the boundary. If that leaves a piece with
                # extra loops (a wrong chunk of surface: stray sheets on shoe
                # soles) and the boundary itself closed, repair the face as
                # built instead.
                bounded = (f.Area > 1e-9 and len(f.Edges) >= n_expected
                           and all(w.isClosed() for w in f.Wires))
                f2 = None
                try:
                    f2 = self._split_face(g, snode, loop_edges, reverse)
                except Exception as exc:
                    self.log.warn("face %d: split fallback failed: %s" % (face["node_id"], exc))
                if f2 is not None and bounded and not self._face_ok(f2, 0):
                    f2 = None              # an empty or broken piece (offset of a periodic loft, SyringePart1)
                if f2 is not None and (not bounded or len(f2.Wires) <= len(loop_edges)):
                    self.log.info("face %d rebuilt by splitting" % face["node_id"])
                    if reverse:
                        f2.reverse()
                    return f2
                if bounded:
                    fixed = self._repair_face(f, n_expected)
                    if fixed is not None:
                        f = fixed
                    self.log.info("face %d kept as bounded (split gave extra loops)" % face["node_id"])
        if reverse and not approx:
            f.reverse()
        if approx:
            self.stats["approx_faces"] += 1
        return f

    def _parted_loops(self, g, loop_edges, reverse):
        """A flat face whose boundary comes back to a corner it has passed, parted there, or None. A hole that
        touches the outline is one loop in SOLIDWORKS; OpenCASCADE needs two that share the corner (the end
        caps of the Hiwin HGL25 blocks)."""
        wires = []
        try:
            for edges in loop_edges:
                run = []
                for e in Part.Wire(edges).OrderedEdges:     # one wire, so that its edges share their corners
                    run.append(e)
                    end = e.lastVertex(True)
                    for k, first in enumerate(run):
                        if first.firstVertex(True).isSame(end):
                            wires.append(Part.Wire(run[k:]))
                            del run[k:]
                            break
                if run:
                    return None
            if len(wires) == len(loop_edges):
                return None
            return self._bounded_face(g, [w.reversed() for w in wires] if reverse else wires)
        except Part.OCCError:
            return None

    def _clear_seam(self, g, face):
        """This cylinder or cone turned about its axis so that its seam crosses the face's boundary as few times
        as it can, away from every corner; `g` itself when its seam is as good already. A notch that reaches
        over the seam otherwise leaves two separate patches, and OpenCASCADE keeps one of them."""
        runs, corners = [], []
        for edge_idx in self._face_edge_ids(face):
            e = self.edge_shape(edge_idx)
            span = e.LastParameter - e.FirstParameter
            run = [g.parameter(e.valueAt(e.FirstParameter + span * k / 32.0))[0] for k in range(33)]
            runs.append(run)
            corners += [run[0], run[-1]]

        def short(a, b):
            return (b - a + math.pi) % TWO_PI - math.pi

        def count(seam):
            crossed = 0
            for run in runs:
                for a, b in zip(run, run[1:]):
                    to_a, to_b = short(seam, a), short(seam, b)
                    if (to_a < 0) != (to_b < 0) and abs(to_a - to_b) < math.pi:
                        crossed += 1
            return crossed, -min((abs(short(seam, c)) for c in corners), default=math.pi)

        now, clear = count(0.0)
        if not now and -clear > 0.01:
            return g
        best = min(count(TWO_PI * (k + 0.5) / 180.0) + (TWO_PI * (k + 0.5) / 180.0,) for k in range(180))
        if best[0] >= now and -clear > 0.01:
            return g
        turned = g.copy()
        turned.rotate(FreeCAD.Placement(g.Center, FreeCAD.Rotation(g.Axis, math.degrees(best[2])), V(0, 0, 0)))
        return turned

    def _hairline_face(self, loop_edges):
        """A face between two edges that share both ends and never part by the sewing tolerance (the 0.001 mm
        step between two end faces of a catalogue part), as a ruled strip; None for any other face.

        Its sides have no length in the file, so cutting the surface along the two edges leaves a whole ring."""
        if len(loop_edges) != 1 or len(loop_edges[0]) != 2:
            return None
        one, two = loop_edges[0]
        try:
            span = one.LastParameter - one.FirstParameter
            if any(two.distToShape(Part.Vertex(one.valueAt(one.FirstParameter + span * k / 8.0)))[0]
                   >= self.sew_tol for k in range(9)):
                return None
            strip = Part.makeRuledSurface(one, two)
            face = strip.Faces[0]
            return face if len(strip.Faces) == 1 and face.isValid() and face.Area > 0 else None
        except Exception:
            return None

    @staticmethod
    def _open_in_uv(f):
        """True when a fillet face's boundary meets in space but not on its surface: the fillet runs out to a
        point, where its whole width is one spot. The face then counts and draws as almost nothing."""
        try:
            if f.Surface.isUPeriodic() or f.Surface.isVPeriodic():
                return False
            u0, u1, v0, v1 = f.Surface.bounds()
            for w in f.Wires:
                ends = []
                for e in w.OrderedEdges:
                    curve, a, b = f.curveOnSurface(e)[:3]
                    a, b = curve.value(a), curve.value(b)
                    ends.append((b, a) if e.Orientation == "Reversed" else (a, b))
                for (_, here), (there, _) in zip(ends, ends[1:] + ends[:1]):
                    if abs(here.x - there.x) > 0.5 * (u1 - u0) or abs(here.y - there.y) > 0.5 * (v1 - v0):
                        return True
            return False
        except Exception:
            return False

    @staticmethod
    def _bounded_face(g, wires):
        sf = Part.ShapeFix.Face(g, 1e-6)
        # OCC 7.8 can crash in FixPeriodicDegenerated (cone apex), so it is
        # disabled; faces it would have repaired go through _split_face.
        sf.FixPeriodicDegeneratedMode = 0
        before = {v.hashCode(): (v, v.Tolerance) for w in wires for v in w.Vertexes}
        for w in wires:
            sf.add(w)
        sf.perform()
        f = sf.face()
        Builder._corners_back(f, before)
        return f

    @staticmethod
    def _corners_back(f, before):
        """Bounding a face can loosen its corners far more than it has to (MODEL 222: 2.2 mm, where 0.001 mm is enough).
        Short edges next to such a corner are lost when the faces are sewn. Each corner gets back the tolerance it
        had, or what this face needs when that is more."""
        try:
            loose = {h: t for h, (v, t) in before.items() if v.Tolerance > max(1.5 * t, 2e-4)}
            if not loose:
                return
            need = dict(loose)
            for w in f.childShapes(False, False):
                for e in w.childShapes(False, False):
                    if e.ShapeType != "Edge":
                        continue
                    line, a, b = f.curveOnSurface(e)[:3]
                    curve = None if e.Degenerated else e.Curve
                    for v in e.childShapes(False, False):
                        h = v.hashCode()
                        if h not in need:
                            continue
                        t = a if v.Orientation == "Forward" else b
                        q = line.value(t)
                        gap = (v.Point - f.Surface.value(q.x, q.y)).Length
                        if curve is not None:
                            gap = max(gap, (v.Point - curve.value(t)).Length)
                        need[h] = max(need[h], 1.05 * gap + 1e-7, e.Tolerance)
            for h in loose:
                v = before[h][0]
                if v.Tolerance > 1.5 * need[h]:
                    v.fixTolerance(need[h], Part.Vertex)
        except Exception:
            pass

    def _seam_at_zero(self, g, f, wires):
        """A closed cylinder or cone face built again on the surface turned so that the face's own seam lies at
        angle 0; `f` itself when it is a plain round face (two circles and the seam), has no seam, has it there
        already or comes out any different.

        OpenCASCADE cuts a face wrong (whole sides lost, invalid pieces) when its seam lies elsewhere and a
        notch ends at the seam (AX108A, part2, 3d part)."""
        try:
            if len(f.Edges) <= 3:
                return f
            start = f.ParameterRange[0]
            if min(start % TWO_PI, -start % TWO_PI) < 1e-6 or not f.isValid() \
                    or not any(e.isSeam(f) for e in f.Edges):
                return f
            turned = g.copy()
            turned.rotate(FreeCAD.Placement(g.Center, FreeCAD.Rotation(g.Axis, math.degrees(start)), V(0, 0, 0)))
            again = self._bounded_face(turned, wires)
            same = (again.isValid() and len(again.Edges) == len(f.Edges)
                    and abs(again.Area - f.Area) <= 1e-6 * abs(f.Area))
            return again if same else f
        except Exception:
            return f

    def _pointed_face(self, g, f, wires, before):
        """A face of an apple or lemon torus that ends in a point on the axis, built again on the part of the surface
        between its two points; `f` itself when it doesn't end there or doesn't come out the same.

        OpenCASCADE only closes a face properly at such a point when the surface ends there too. Otherwise the
        face's edges miss their own lines (0.13 mm on HANDLE) and every cut through it is faulty."""
        try:
            tube, at, axis = g.BasisCurve, g.Location, g.Direction
            if tube.__class__.__name__ != "Circle" or any(e.Degenerated for e in f.Edges):
                return f
            away = tube.Center - at
            away = away - axis * away.dot(axis)                      # from the axis to the centre of the tube
            if not 1e-9 < away.Length < tube.Radius:
                return f
            half = math.acos(-away.Length / tube.Radius)
            out = tube.parameter(tube.Center + away.normalize() * tube.Radius)
            ends = (out - half, out + half)
            points = [tube.value(t) for t in ends]
            if not any(v.Point.distanceToPoint(p) < 1e-3 for w in wires for v in w.Vertexes for p in points):
                return f
            middle = 0.5 * sum(f.ParameterRange[2:])
            start = ends[0] if (middle - ends[0]) % TWO_PI < 2 * half else ends[1]
            stop = ends[1] if start == ends[0] else ends[0] + TWO_PI
            after = self._tolerances(wires)
            self._put_back(before)
            again = self._bounded_face(Part.SurfaceOfRevolution(Part.ArcOfCircle(tube, start, stop), at, axis), wires)
            if (self._face_ok(again, len(f.Edges)) and again.normalAt(*self._middle(again)).dot(
                    f.normalAt(*self._middle(f))) > 0 and abs(again.Area - f.Area) <= 0.01 * abs(f.Area)):
                return again
            self._put_back(after)
        except Exception as exc:
            self.log.info("a pointed torus face stays as it is: %s" % exc)
        return f

    @staticmethod
    def _middle(f):
        u0, u1, v0, v1 = f.ParameterRange
        return 0.5 * (u0 + u1), 0.5 * (v0 + v1)

    @staticmethod
    def _revolution_cap(g, edges, pole):
        """The part of a surface of revolution between one closed iso-line loop (a circle round the axis) and
        a pole on the axis, or None. The profile arc chosen is the one that reaches the pole without crossing
        the axis first."""
        try:
            u0, u1, v0, v1 = g.bounds()
            vals = []
            for e in edges:
                for i in range(9):
                    p = e.valueAt(e.FirstParameter + (e.LastParameter - e.FirstParameter) * i / 8.0)
                    uv = g.parameter(p)
                    if (g.value(*uv) - p).Length > 1e-3:
                        return None           # the loop is not on this surface
                    vals.append(uv[1])
            if max(vals) - min(vals) > 1e-6:
                return None
            ve = sum(vals) / len(vals)
            pp = _v(pole)
            vp = g.parameter(pp)[1]
            if (g.value(0.0, vp) - pp).Length > 1e-3:
                return None
            period = v1 - v0
            axis_pt, axis_dir = g.Location, g.Direction

            def axis_dist(v):
                q = g.value(0.0, v) - axis_pt
                return (q - axis_dir * q.dot(axis_dir)).Length

            scale = max(axis_dist(ve), 1e-6)
            best = None
            for a, b in ((ve, vp), (vp, ve)):
                if b <= a:
                    b += period
                n = 64
                inner = [a + (b - a) * k / n for k in range(1, n)]
                if any(axis_dist(v) < 1e-4 * scale for v in inner):
                    continue                  # crosses the axis before the pole: the other arc
                if best is None or (b - a) < (best[1] - best[0]):
                    best = (a, b)
            if best is None:
                return None
            face = g.toShape(u0, u1, best[0], best[1])
            return face if face.isValid() and face.Area > 1e-9 else None
        except Exception:
            return None

    @staticmethod
    def _iso_band(g, loop_edges):
        """A periodic surface bounded by two closed loops that each run along one iso line of the closed direction
        (the two end circles of a loft): the band of surface between them, or None."""
        try:
            if len(loop_edges) != 2 or g.__class__.__name__ != "BSplineSurface":
                return None
            u0, u1, v0, v1 = g.bounds()
            for periodic, k in ((g.isUPeriodic(), 1), (g.isVPeriodic(), 0)):
                if not periodic:
                    continue
                levels = []
                for le in loop_edges:
                    vals = []
                    for e in le:
                        for i in range(9):
                            p = e.valueAt(e.FirstParameter + (e.LastParameter - e.FirstParameter) * i / 8.0)
                            vals.append(g.parameter(p)[k])
                    if max(vals) - min(vals) > 1e-6 * max(1.0, abs(v1 - v0) if k else abs(u1 - u0)):
                        break
                    levels.append(sum(vals) / len(vals))
                else:
                    lo, hi = sorted(levels)
                    if hi - lo < 1e-9:
                        return None
                    return g.toShape(u0, u1, lo, hi) if k == 1 else g.toShape(lo, hi, v0, v1)
            return None
        except Exception:
            return None

    @staticmethod
    def _stray_edges(g, f, boundary, tol=0.01):
        """True if a periodic B-surface face has an edge that is neither on its XT boundary nor a seam."""
        try:
            if g.__class__.__name__ != "BSplineSurface" or not (g.isUPeriodic() or g.isVPeriodic()):
                return False
            ref = Part.Compound(boundary)
            for e in f.Edges:
                if e.Length < 1e-6:
                    continue
                m = e.valueAt(0.5 * (e.FirstParameter + e.LastParameter))
                u, v = g.parameter(m)
                u0, u1, v0, v1 = g.bounds()
                if (g.isUPeriodic() and min(abs(u - u0), abs(u - u1)) < 1e-6) or \
                        (g.isVPeriodic() and min(abs(v - v0), abs(v - v1)) < 1e-6):
                    continue                  # the seam OpenCASCADE puts in
                if ref.distToShape(Part.Vertex(m))[0] > tol:
                    return True
            return False
        except Exception:
            return False

    @staticmethod
    def _edges_on_face(f, tol):
        """True if every boundary edge lies within `tol` mm of the face's surface.
        ShapeFix.Face already projected the edges onto the surface and raised
        each edge's tolerance to the gap it found, so this costs nothing
        (sampling the edges with surface.parameter() takes seconds on large
        B-splines)."""
        try:
            return f.getTolerance(1, Part.Edge) <= tol
        except Exception:
            return False

    @staticmethod
    def _repair_face(f, n_expected):
        """Standard OCC repair (e.g. a boundary that crosses itself in the
        surface's parameter space). Returns the repaired face only if it is
        still one face with the same boundary and area, else None."""
        try:
            sfs = Part.ShapeFix.Shape(f.copy())
            sfs.perform()
            r = sfs.shape()
            if r.ShapeType != "Face" or not r.isValid():
                return None
            if len(r.Wires) != len(f.Wires) or len(r.Edges) < n_expected:
                return None
            if abs(r.Area - f.Area) > 0.01 * max(abs(f.Area), 1e-9):
                return None
            return r
        except Exception:
            return None

    @staticmethod
    def _face_ok(f, n_expected):
        try:
            return f.isValid() and f.Area > 1e-9 and len(f.Edges) >= n_expected
        except Exception:
            return False

    def _widened_face(self, face, s, wires, f, n_expected, before):
        """(surface, face, whether its wires were turned) on the widened surface of a rolling-ball fillet
        (_widened_arcs), when that suits the boundary better than `f`; else None.

        Bounding a face loosens its edges and corners in place, so they get their tolerance `before` that back first.
        A corner left at 2.2 mm (MODEL 222) swallows the short edges next to it."""
        after = self._tolerances(wires)
        sound, slack = self._face_ok(f, n_expected) and not self._open_in_uv(f), self._slack(f)
        try:
            g = self._rolling_ball(face, s, widened=True)
            for turned in (False, True):
                self._put_back(before)
                f2 = self._bounded_face(g, [w.reversed() for w in wires] if turned else wires)
                if (self._face_ok(f2, n_expected) and not self._open_in_uv(f2)
                        and (not sound or self._slack(f2) < slack)):
                    return g, f2, turned
        except Exception as exc:
            self.log.info("face %d: no wider fillet surface: %s" % (face["node_id"], exc))
        self._put_back(after)
        return None

    @staticmethod
    def _tolerances(wires):
        """The tolerance of every edge and corner of `wires`, for _put_back."""
        return [(x, x.Tolerance, kind) for w in wires for xs, kind in ((w.Edges, Part.Edge), (w.Vertexes, Part.Vertex))
                for x in xs]

    @staticmethod
    def _put_back(tolerances):
        for x, tolerance, kind in tolerances:
            x.fixTolerance(tolerance, kind)

    @staticmethod
    def _slack(f):
        """How far, in mm, a face's edges had to be loosened to lie on its surface."""
        return f.getTolerance(1, Part.Edge)

    def _fits(self, f, n_expected):
        """A sound fillet face whose edges lie on it."""
        return self._face_ok(f, n_expected) and not self._open_in_uv(f) and self._slack(f) < 0.005

    def _split_face(self, g, snode, loop_edges, reverse):
        """Cut an oversized patch of the surface with the face boundary; keep the
        piece on the material side of the first boundary edge."""
        edges = [e for le in loop_edges for e in le]
        uvs = []
        for e in edges:
            for k in range(9):
                p = e.valueAt(e.FirstParameter + (e.LastParameter - e.FirstParameter) * k / 8.0)
                uvs.append(g.parameter(p))
        us = [uv[0] for uv in uvs]
        vs = [uv[1] for uv in uvs]
        name = g.__class__.__name__
        if name in ("Sphere", "Toroid"):
            big = g.toShape()
        else:
            ulo, uhi = min(us), max(us)
            vlo, vhi = min(vs), max(vs)
            du = (uhi - ulo) * 0.1 + 1e-3
            dv = (vhi - vlo) * 0.1 + 1e-3
            ulo, uhi = ulo - du, uhi + du
            vlo, vhi = vlo - dv, vhi + dv
            try:
                if g.isUPeriodic():
                    ulo, uhi = 0.0, g.UPeriod()
            except Exception:
                pass
            try:
                if g.isVPeriodic():
                    vlo, vhi = 0.0, g.VPeriod()
            except Exception:
                pass
            if name == "Cone":
                va = -g.Radius / math.sin(g.SemiAngle)
                # extend to the apex (the face may contain it), never past it
                if va <= min(vs) + 1e-9:
                    vlo = va
                elif va >= max(vs) - 1e-9:
                    vhi = va
            b = g.bounds()
            if name not in ("Plane", "Cylinder", "Cone", "SurfaceOfExtrusion"):
                ulo, uhi = max(ulo, b[0]), min(uhi, b[1])
                vlo, vhi = max(vlo, b[2]), min(vhi, b[3])
            big = g.toShape(ulo, uhi, vlo, vhi)
        res, _ = big.generalFuse(edges, 1e-5)
        pieces = res.Faces
        if not pieces:
            return None
        # material side: left of the first edge w.r.t. the (oriented) face normal
        e = loop_edges[0][0]
        tm = 0.5 * (e.FirstParameter + e.LastParameter)
        m = e.valueAt(tm)
        tan = e.tangentAt(tm)
        if e.Orientation == "Reversed":
            tan = tan * -1
        u, v = g.parameter(m)
        n = g.normal(u, v)
        if reverse:
            n = n * -1
        left = n.cross(tan)
        if left.Length < 1e-12:
            return None
        left.normalize()
        eps = min(0.05, max(1e-3, 0.02 * e.Length))
        q = m + left * eps
        qu, qv = g.parameter(q)
        q = g.value(qu, qv)
        best = min(pieces, key=lambda pc: pc.distToShape(Part.Vertex(q))[0])
        return best

    def _close_wire(self, edges):
        try:
            sw = Part.Wire(Part.__sortEdges__(edges))
            if sw.isClosed():
                return sw
        except Exception:
            pass

        # join the loop with slightly wider vertex tolerances. Fresh edges are
        # made from the curves, because the cached ones may carry vertices that
        # a neighbouring face's repair moved or bloated. Without this the face
        # falls back to _split_face, which can keep the wrong piece of surface
        # (a stray hoop on a shoe rim).
        try:
            fresh = []
            for e in edges:
                ne = e.Curve.toShape(e.FirstParameter, e.LastParameter)
                fresh.append(ne.reversed() if e.Orientation == "Reversed" else ne)
            n = len(fresh)
            gap = max((_start_point(fresh[i].reversed()) - _start_point(fresh[(i + 1) % n])).Length
                      for i in range(n))
            if gap < self.sew_tol:
                for ne in fresh:
                    ne.fixTolerance(max(gap * 1.5, 1e-6), Part.Vertex)
                w = Part.Wire(fresh)
                if w.isClosed() and len(w.Edges) == n:
                    return w
        except Exception:
            pass
        w = Part.Wire(edges)
        fix = Part.ShapeFix.Wire()
        fix.load(w)
        fix.ClosedWireMode = True
        fix.perform()
        return fix.wire()

    # ------------------------------------------------------------ blends
    def _support_surface(self, s, face, depth=0):
        """Surface a blend rolls on; may itself be a (cached, approximated) blend."""
        if s.type != 56:
            return self.surface(s)[0]
        r = s["range"]
        if not r[0] and not r[1]:
            # cliff edge: the ball touches the edge curve (the blend's spine)
            spine = self.node(s["spine"])
            if spine.type in (30, 31, 32, 134):
                return self.exact_curve(spine)
            return self._full_curve(spine)
        key = ("blend", s.index)
        if not depth:
            key = ("blend face", s.index)         # only the stretch its own faces use
        if key not in self._surf:
            if depth > 4:
                raise BuildError("blend chain too deep")
            self._surf[key] = self._rolling_ball(face, s, depth)
        return self._surf[key]

    def approx_surface(self, face, s):
        """B-spline approximation of a surface with no OpenCASCADE equivalent."""
        if s.type == 56:
            try:
                return self._rolling_ball(face, s)
            except Exception as exc:
                self.log.warn("blend face %d: %s; using a filled surface" % (face["node_id"], exc))
        return self._filled_surface(face)

    def _filled_surface(self, face):
        edges = []
        for loop in self.face_loops(face):
            for fin in self.loop_fins(loop):
                if fin.get("edge"):
                    edges.append(self.edge_shape(fin["edge"]))
            break
        filled = Part.makeFilledFace(edges)
        return filled.Surface

    def _rolling_ball(self, face, s, depth=0, widened=False):
        spine = self.node(s["spine"])
        s1, s2 = self.node(s["surface"][0]), self.node(s["surface"][1])
        r1, r2 = s["range"]
        radius = abs(r1 if r1 else r2)
        if radius <= 0:
            raise BuildError("zero blend radius")
        g1 = self._support_surface(s1, face, depth + 1) if self._rolled(s1) is not s1 else None
        g2 = self._support_surface(s2, face, depth + 1) if self._rolled(s2) is not s2 else None
        spts, closed = self._spine_points(spine, face)
        if closed and not depth:
            spts, closed = self._used_spine(spts, s)
        rows = []
        contacts = [(self._contact(s1, g1, c, radius * MM), self._contact(s2, g2, c, radius * MM)) for c in spts]
        if widened:
            if closed:
                raise BuildError("a closed spine has no end to run past")
            rows = self._widened_arcs(spts, contacts, radius)
        for c, (q1, q2) in zip(spts, contacts) if not rows else ():
            d1 = G.unit(G.sub(q1, c))
            d2 = G.unit(G.sub(q2, c))
            ang = math.acos(max(-1.0, min(1.0, G.dot(d1, d2))))
            row = []
            m = 9
            for j in range(m):
                tt = j / (m - 1)
                if ang < 1e-9:
                    d = d1
                else:
                    a = math.sin((1 - tt) * ang) / math.sin(ang)
                    b = math.sin(tt * ang) / math.sin(ang)
                    d = G.add(G.mul(d1, a), G.mul(d2, b))
                row.append(_v(G.add(c, G.mul(d, radius))))
            rows.append(row)
        if closed:
            rows.append(rows[0])
        bs = Part.BSplineSurface()
        bs.interpolate(rows)
        if closed and bs.isUClosed():
            # a fillet round a closed spine (pin.sldprt: an ellipse) whose face crosses where the spine starts:
            # without a periodic seam that face comes out empty
            try:
                bs.setUPeriodic()
            except Exception:
                pass
        return bs

    @staticmethod
    def _widened_arcs(spts, contacts, radius):
        """The rows of a rolling-ball surface with its arcs drawn 6 degrees past both contacts, for a face that
        cannot be cut from the surface between them.

        The ball can lose a support before the spine ends: the nearest point of a patch that has run out is not a
        contact, so the arcs jump and the surface folds beside the face. There the directions of the nearest good
        spine point are carried along. And where a fillet runs out to a point its last arcs have no width."""
        n = len(spts)
        centres = [_v(c) for c in spts]
        away = [[_v(q) - c for q in pair] for c, pair in zip(centres, contacts)]
        size = radius * MM
        good = [i for i in range(n) if all(abs(d.Length - size) < 1e-3 for d in away[i])]
        if n < 4 or len(good) < 4:
            raise BuildError("too few contacts")
        along = []
        for i in range(n):
            before, after = centres[i] - centres[max(i - 1, 0)], centres[min(i + 1, n - 1)] - centres[i]
            a, b = before.Length, after.Length
            if a < 1e-9 and b < 1e-9:
                raise BuildError("spine points coincide")
            t = after * (a / b) + before * (b / a) if a > 1e-9 and b > 1e-9 else before + after
            along.append(t.normalize())

        def across(d, t):                       # d turned square to the spine
            return (d - t * d.dot(t)).normalize()

        def angle(i, j):                        # from the first contact to the second, about the spine
            d1, d2 = (across(d, along[i]) for d in away[j])
            return d1, math.atan2(d1.cross(d2).dot(along[i]), d1.dot(d2))

        side = 1.0 if sum(angle(i, i)[1] for i in good) > 0 else -1.0
        arcs = []
        for i in range(n):
            d1, turn = angle(i, i if i in good else min(good, key=lambda j: abs(j - i)))
            arcs.append((d1, turn * side))
        spare = math.radians(6)
        rows = []
        for c, t, (d1, turn) in zip(centres, along, arcs):
            other = t.cross(d1) * side
            row = []
            for j in range(9):
                a = -spare + (turn + 2 * spare) * j / 8.0
                row.append(c + (d1 * math.cos(a) + other * math.sin(a)) * size)
            rows.append(row)
        return rows

    @staticmethod
    def _foot(g, pv):
        """Closest point (metres) on a support surface or, for cliff edges, a curve."""
        uv = g.parameter(pv)
        q = g.value(*uv) if isinstance(uv, tuple) else g.value(uv)
        return (q.x / MM, q.y / MM, q.z / MM)

    def _spine_points(self, spine, face):
        if spine.type in (38, 137):
            pts, closed = self.sample_curve(spine)
            if not closed and len(pts) >= 2:
                # extend a little past both ends so the surface covers the face
                a0, a1 = pts[0], pts[1]
                b0, b1 = pts[-1], pts[-2]
                pts = [G.add(a0, G.mul(G.sub(a0, a1), 1.0))] + pts + [G.add(b0, G.mul(G.sub(b0, b1), 1.0))]
            return self._resample(pts, closed), closed
        if spine.type in (31, 32):
            n = 72
            return [G.curve_eval(self.t, spine, TWO_PI * i / n) for i in range(n)], True
        rng = G.curve_range(self.t, spine)
        if spine.type == 30 or rng is None:
            # bound an infinite line by the face's vertices
            ps = []
            for loop in self.face_loops(face):
                for fin in self.loop_fins(loop):
                    p = self.point_of(fin["vertex"])
                    if p is not None:
                        ps.append(G.dot(G.sub(p, spine["pvec"]), spine["direction"]))
            if not ps:
                raise BuildError("cannot bound blend spine")
            lo, hi = min(ps), max(ps)
            pad = 0.05 * (hi - lo) + 1e-6
            rng = (lo - pad, hi + pad)
        n = 24
        pts = [G.curve_eval(self.t, spine, rng[0] + (rng[1] - rng[0]) * i / (n - 1)) for i in range(n)]
        return pts, False

    def _used_spine(self, pts, s):
        """(points, closed): the stretch of a closed spine that the faces on this blend use, with a little to
        spare at both ends; all of it when they go right round.

        A fillet along part of an ellipse otherwise gets the whole ring as its surface, and a face that crosses
        where the ring starts is cut out as everything but itself (a 2025 bracket: 932 mm2 for 72 mm2)."""
        n = len(pts)
        hit = [False] * n
        for face in self.t.of_type(14):
            if face["surface"] != s.index:
                continue
            for edge_idx in self._face_edge_ids(face):
                e = self.edge_shape(edge_idx)
                span = e.LastParameter - e.FirstParameter
                before = None
                for k in range(33):
                    q = e.valueAt(e.FirstParameter + span * k / 32.0)
                    p = (q.x / MM, q.y / MM, q.z / MM)
                    at = min(range(n), key=lambda i: G.dist(pts[i], p))
                    hit[at] = True
                    if before is not None:
                        step = (at - before + n // 2) % n - n // 2      # the short way round
                        for i in range(abs(step)):
                            hit[(before + (i if step > 0 else -i)) % n] = True
                    before = at
        if all(hit) or not any(hit):
            return pts, True
        best = (0, 0)
        for i in range(n):
            if hit[i] and not hit[(i + 1) % n]:
                k = 1
                while not hit[(i + k) % n]:
                    k += 1
                best = max(best, (k, i))
        gap, last = best                          # pts[last] is used, and the next used one is gap further on
        if gap < 4:
            return pts, True
        spare = min(3, (gap - 1) // 2)
        first = last + gap - spare
        return [pts[i % n] for i in range(first, last + n + spare + 1)], False

    @staticmethod
    def _resample(pts, closed, max_pts=60):
        if len(pts) <= max_pts:
            return pts
        step = len(pts) / float(max_pts)
        out = [pts[int(i * step)] for i in range(max_pts)]
        if not closed and out[-1] is not pts[-1]:
            out.append(pts[-1])
        return out

    # ------------------------------------------------------------ bodies
    def build_body(self, body, shells):
        built = []
        for shell_faces in shells:
            for f in shell_faces:
                self.stats["faces"] += 1
                try:
                    built.append([f, self._ready.get(f.index) or self.face_shape(f)])
                except Exception as exc:
                    self.stats["failed_faces"] += 1
                    self.log.warn("face %s skipped: %s" % (f["node_id"], exc))
        if not built:
            raise BuildError("no faces could be built")
        first = {f.index: shape for f, shape in built}
        self._propagate_splits(built)
        body_type = body["body_type"] if body is not None else None
        said = len(self.log.warnings)
        shape, kind = self._assemble([fs for _, fs in built], body_type)
        if (body_type == 1 and kind == "solid" and len(shells) > 1
                and len(built) == sum(map(len, shells)) and len(shape.Solids) == len(shells)):
            shape = self._enclosed_voids(body, shells, shape)
        if kind == "partial" and not self._cylinder_seams and len(shells) == 1 and len(built) == len(shells[0]):
            try:
                recovered = self._retry_crossed_bores(body, shells)
            except Exception as exc:
                recovered = None
                self.log.info("could not reparameterize a crossed-bore seam: %s" % exc)
            if recovered is not None:
                shape, self.last_appearance = recovered
                self.log.info("closed the crossed bores using a source intersection as the cylinder seam")
                del self.log.warnings[said:]             # "not a closed solid" no longer holds
                return shape, "solid"
            recovered = self._retry_clear_seams(body, shells, first)
            if recovered is not None:
                shape, self.last_appearance = recovered
                self.log.info("closed the shell by moving the seams of its cylinders and cones")
                del self.log.warnings[said:]             # "not a closed solid" no longer holds
                return shape, "solid"
            recovered = self._retry_to_vertices(body, shells, first)
            if recovered is not None:
                shape, self.last_appearance = recovered
                self.log.info("closed the shell by running its edges to their vertices")
                del self.log.warnings[said:]             # "not a closed solid" no longer holds
                return shape, "solid"
            recovered = self._retry_trimmed_cylinder(body, shells, built, shape)
            if recovered is not None:
                shape, self.last_appearance = recovered
                self.log.info("closed the shell by moving a trimmed cylinder's seam")
                del self.log.warnings[said:]             # "not a closed solid" no longer holds
                return shape, "solid"
        if kind == "partial" and len(built) == sum(map(len, shells)):
            shape, kind = self._retry_wider_sewing(built, body_type, shape, kind)
            if kind == "solid":
                del self.log.warnings[said:]             # "not a closed solid" no longer holds
        self.last_appearance = self.appearance(body, built, shape)
        return shape, kind

    def _retry_wider_sewing(self, built, body_type, partial, kind):
        """Every face was built but a few edges stayed open (offset or blend faces whose
        intersection curves were approximated, as in some SOLIDWORKS 2025 parts). Sew again with
        a wider tolerance, the smallest that closes it; keep the result only when it is one valid closed solid
        with every face. No tolerance closes a body with a broken face (AX-003: 3 s each)."""
        if not all(fs.isValid() for _, fs in built):
            return partial, kind
        for tolerance in (1e-5, 1e-4, 1e-3, 0.01, 0.05):
            try:
                result, closed = self._assemble([fs for _, fs in built], body_type, tolerance)
            except Exception as exc:
                self.log.info("sewing at %g mm failed: %s" % (tolerance, exc))
                continue
            if (closed == "solid" and result.Solids and result.isValid()
                    and len(result.Faces) == len(built) and all(so.Volume > 0 for so in result.Solids)):
                self.log.info("closed the shell by sewing at %g mm" % tolerance)
                return result, "solid"
        return partial, kind

    def _retry_clear_seams(self, body, shells, first):
        """Build the body again with every cylinder's and cone's seam where it crosses that face's boundary
        least (_clear_seam). Kept only when it gives one valid closed solid with every face.
        `first` holds the faces as built before; those that stay the same are used again."""
        if self._move_seams:
            return None
        moved = set()
        for face in shells[0]:
            snode = self.node(face["surface"])
            if snode.type in (51, 52):
                g, _flip = self.surface(snode)
                if self._clear_seam(g, face) is not g:
                    moved.add(face.index)
        if not moved:
            return None
        attempt = Builder(self.t, sew_tolerance=self.sew_tol)
        attempt._move_seams = True
        attempt._surf, attempt._curve, attempt._edge = self._surf, self._curve, dict(self._edge)
        attempt._ready = {i: shape for i, shape in first.items() if i not in moved}
        return self._closed_attempt(attempt, body, shells)

    def _retry_to_vertices(self, body, shells, first):
        """Build the faces again whose fitted edges stop a few um short of their vertices (_to_vertices)."""
        if self._reach_vertices or self._move_seams:
            return None
        attempt = Builder(self.t, sew_tolerance=self.sew_tol)
        attempt._reach_vertices = True
        attempt._surf, attempt._curve = self._surf, self._curve
        moved = set()
        for face in shells[0]:
            for edge_idx in self._face_edge_ids(face):
                shape = self.edge_shape(edge_idx)
                p0, p1 = self.edge_ends(self.node(edge_idx))
                if self._to_vertices(shape, p0, p1) is not shape:
                    moved.add(face.index)
                else:
                    attempt._edge[edge_idx] = shape
        if not moved:
            return None
        attempt._ready = {i: shape for i, shape in first.items() if i not in moved}
        return self._closed_attempt(attempt, body, shells)

    def _closed_attempt(self, attempt, body, shells):
        if any(not shape.isValid() for shape in attempt._ready.values()):
            return None                       # a broken face that stays as it is: no other way closes the body
        try:
            result, kind = attempt.build_body(body, shells)
            if (kind == "solid" and len(result.Solids) == 1 and len(result.Faces) == len(shells[0])
                    and result.isClosed() and result.isValid() and result.Volume > 0):
                return result, attempt.last_appearance
        except Exception as exc:
            self.log.info("another way to build the body failed: %s" % exc)
        return None

    def _retry_trimmed_cylinder(self, body, shells, built, partial):
        """Try the opposite seam on cylinders where the first seam merged trim wires."""
        if len(partial.Shells) != 1 or len(partial.Faces) != len(built):
            return None
        surfaces = {}
        for face, shape in built:
            surface = self.node(face["surface"])
            loops = self.face_loops(face)
            # A full cylinder's two end loops may normally become one wire with a seam.
            if surface.type == 51 and len(loops) > 2 and len(shape.Wires) < len(loops):
                surfaces[surface.index] = surface
        if not surfaces:
            return None
        old_areas = sorted(face.Area for face in partial.Faces)
        for surface in surfaces.values():
            attempt = Builder(self.t, sew_tolerance=self.sew_tol)
            attempt._cylinder_seams[surface.index] = G.mul(surface["x_axis"], -1)
            try:
                result, kind = attempt.build_body(body, shells)
                if (kind != "solid" or len(result.Solids) != 1 or len(result.Faces) != len(built)
                        or not result.isClosed() or not result.isValid()
                        or not math.isclose(result.Volume, partial.Volume, rel_tol=1e-6)):
                    continue
                if not all(math.isclose(a, b, rel_tol=1e-6, abs_tol=1e-4)
                           for a, b in zip(old_areas, sorted(face.Area for face in result.Faces), strict=True)):
                    continue
                if self._same_trimmed_boundary(partial, result) and self._same_trimmed_boundary(result, partial):
                    return result, attempt.last_appearance
            except Exception as exc:
                self.log.info("could not move a trimmed cylinder's seam: %s" % exc)
        return None

    @staticmethod
    def _same_trimmed_boundary(source, target):
        shell, = target.Shells
        for edge in source.Edges:
            first, last = edge.FirstParameter, edge.LastParameter
            for i in range(9):
                point = edge.valueAt(first + (last - first) * i / 8)
                if shell.distToShape(Part.Vertex(point))[0] > 1e-4:
                    return False
        return True

    def _crossed_bore_topology(self, faces):
        """Qualify a centred cuboid with two perpendicular, equal-radius through bores."""
        if len(faces) != 10:
            return None
        planes, groups = [], {}
        for face in faces:
            surface = self.node(face["surface"])
            if surface.type == 50:
                planes.append(surface)
            elif surface.type == 51:
                groups.setdefault(surface.index, (surface, []))[1].append(face)
        if len(planes) != 6 or len(groups) != 2 or any(len(group) != 2 for _, group in groups.values()):
            return None
        (first, _), (second, _) = groups.values()
        axes = [G.unit(surface["axis"]) for surface in (first, second)]
        tolerance = 1e-10  # metres in the native graph
        radius = first["radius"]
        if (abs(G.dot(*axes)) > 1e-10 or radius <= 0
                or not math.isclose(second["radius"], radius, rel_tol=1e-9, abs_tol=tolerance)):
            return None
        axes.append(G.unit(G.cross(*axes)))
        bounds = [[], [], []]
        for plane in planes:
            normal = G.unit(plane["normal"])
            index = max(range(3), key=lambda i: abs(G.dot(axes[i], normal)))
            if G.norm(G.cross(normal, axes[index])) > 1e-10:
                return None
            bounds[index].append(G.dot(plane["pvec"], axes[index]))
        if any(len(pair) != 2 for pair in bounds):
            return None
        lengths = [max(pair) - min(pair) for pair in bounds]
        if not all(math.isfinite(length) and length > 2 * radius for length in lengths):
            return None

        centers = [sum(pair) / 2 for pair in bounds]
        shared = None
        usage = {}
        for axis, (surface, group) in enumerate(groups.values()):
            if any(abs(G.dot(surface["pvec"], axes[i]) - center) > tolerance
                   for i, center in enumerate(centers) if i != axis):
                return None
            caps = []
            for face in group:
                loops = self.face_loops(face)
                if len(loops) != 2:
                    return None
                loop_fins = sorted(map(self.loop_fins, loops), key=len)
                rim, intersection = loop_fins
                if len(rim) != 1 or len(intersection) != 2 or rim[0]["vertex"]:
                    return None
                rim_edge = self.node(rim[0]["edge"])
                circle = self.node(rim_edge["curve"]) if rim_edge else None
                if (circle is None or circle.type != 31
                        or G.norm(G.cross(G.unit(circle["normal"]), axes[axis])) > 1e-10
                        or abs(circle["radius"] - radius) > tolerance
                        or any(abs(G.dot(circle["centre"], axes[i]) - center) > tolerance
                               for i, center in enumerate(centers) if i != axis)):
                    return None
                caps.append(G.dot(circle["centre"], axes[axis]))
                junctions = {fin["vertex"] for fin in intersection}
                if len(junctions) != 2 or 0 in junctions or (shared is not None and junctions != shared):
                    return None
                shared = junctions
                for fin in intersection:
                    index = fin["edge"]
                    edge = self.node(index)
                    curve = self.node(edge["curve"]) if edge else None
                    if curve is None or curve.type != 32:
                        return None
                    usage[index] = usage.get(index, 0) + 1
            if any(abs(a - b) > tolerance for a, b in zip(sorted(caps), sorted(bounds[axis]))):
                return None
        if len(usage) != 4 or any(count != 2 for count in usage.values()):
            return None
        points = [self.point_of(index) for index in sorted(shared)]
        if any(point is None for point in points):
            return None
        volume = math.prod(lengths) - math.pi * radius**2 * sum(lengths[:2]) + 16 * radius**3 / 3
        return (first, second), points, volume * MM**3

    def _retry_crossed_bores(self, body, shells):
        topology = self._crossed_bore_topology(shells[0])
        if topology is None:
            return None
        cylinders, junctions, volume = topology
        for surface in cylinders:
            axis = G.unit(surface["axis"])
            for junction in junctions:
                delta = G.sub(junction, surface["pvec"])
                radial = G.sub(delta, G.mul(axis, G.dot(delta, axis)))
                if not math.isclose(G.norm(radial), surface["radius"], rel_tol=1e-9, abs_tol=1e-10):
                    continue
                attempt = Builder(self.t, sew_tolerance=self.sew_tol)
                attempt._cylinder_seams[surface.index] = G.unit(radial)
                result, kind = attempt.build_body(body, shells)
                if (kind == "solid" and len(result.Solids) == 1 and len(result.Faces) == len(shells[0])
                        and result.isValid() and result.isClosed()
                        and math.isclose(result.Volume, volume, rel_tol=1e-6)):
                    return result, attempt.last_appearance
        return None

    # ------------------------------------------------------------ colours
    def colour_attributes(self):
        ""


        if hasattr(self, "_colours"):
            return self._colours
        names = {}
        for d in self.t.of_type(80):
            ident = self.node(d["identifier"])
            names[d.index] = ident["string"] if ident else ""
        colours, trans = {}, {}
        for a in self.t.of_type(81):
            name = names.get(a["definition"], "")
            if not name.startswith(("SDL/TYSA_COLOUR", "SDL/TYSA_TRANSLUCENCY")):
                continue
            vals = []
            for fi in a["fields"] or []:
                v = self.node(fi)
                if v is not None and v.type == 83 and v["values"]:
                    vals.extend(v["values"])
            if name.startswith("SDL/TYSA_COLOUR") and len(vals) >= 3:
                colours[a["owner"]] = tuple(max(0.0, min(1.0, float(x))) for x in vals[:3])
            elif name.startswith("SDL/TYSA_TRANSLUCENCY") and vals:
                trans[a["owner"]] = max(0.0, min(1.0, float(vals[0])))
        self._colours = (colours, trans)
        return self._colours

    def appearance(self, body, built, shape):
        """Colours for a rebuilt body: {'color', 'transparency', 'faces'} where
        'faces' lists one colour per face of `shape` (or is None if all equal)."""
        colours, trans = self.colour_attributes()
        bidx = body.index if body is not None else None
        body_col = colours.get(bidx)
        out = {"color": body_col, "transparency": trans.get(bidx, 0.0), "faces": None}
        face_cols = [colours.get(f.index, body_col) for f, _ in built]
        if not any(c is not None and c != body_col for c in face_cols):
            return out
        default = body_col or (0.8, 0.8, 0.9)
        try:
            out["faces"] = self._map_face_colours(built, shape, [c or default for c in face_cols], default)
        except Exception as exc:
            self.log.warn("face colours could not be mapped: %s" % exc)
        if out["color"] is None and out["faces"]:
            # most common face colour stands in for the body colour
            out["color"] = max(set(out["faces"]), key=out["faces"].count)
        return out

    @staticmethod
    def _map_face_colours(built, shape, cols, default):
        """Match faces of the finished shape to the faces we built (sewing and
        repair can copy faces) by centre of mass and area, then give each its colour."""
        grid = {}
        info = []
        for i, (_, fs) in enumerate(built):
            try:
                c, a = fs.CenterOfMass, fs.Area
            except Exception:
                continue
            info.append((i, c, a, fs))
            key = (round(c.x, 1), round(c.y, 1), round(c.z, 1))
            grid.setdefault(key, []).append(len(info) - 1)
        result = []
        for f in shape.Faces:
            c, a = f.CenterOfMass, f.Area
            best = None
            kx, ky, kz = round(c.x, 1), round(c.y, 1), round(c.z, 1)
            for dx in (-0.1, 0, 0.1):
                for dy in (-0.1, 0, 0.1):
                    for dz in (-0.1, 0, 0.1):
                        for j in grid.get((round(kx + dx, 1), round(ky + dy, 1), round(kz + dz, 1)), ()):
                            i, c2, a2, _ = info[j]
                            d = (c - c2).Length + abs(a - a2) / max(a, 1e-9)
                            if best is None or d < best[0]:
                                best = (d, i)
            if best is None or best[0] > 1e-2:
                # fall back: the built face that contains a point of this face
                try:
                    u0, u1, v0, v1 = f.ParameterRange
                    p = f.valueAt(0.5 * (u0 + u1), 0.5 * (v0 + v1))
                    if not f.isInside(p, 1e-6, True):
                        p = f.Vertexes[0].Point if f.Vertexes else c
                    vx = Part.Vertex(p)
                    best = min(((fs.distToShape(vx)[0], i) for i, _, _, fs in info), default=None)
                except Exception:
                    best = None
            result.append(cols[best[1]] if best is not None else default)
        return result

    def _face_edge_ids(self, face):
        ids = []
        for loop in self.face_loops(face):
            for fin in self.loop_fins(loop):
                if fin.get("edge"):
                    ids.append(fin["edge"])
        return ids

    @staticmethod
    def _order_closed_pieces(eshape, parts, tolerance=1e-4):
        """Orient a closed edge's split pieces by tangent and connected endpoints."""
        if abs(sum(part.Length for part in parts) - eshape.Length) > tolerance:
            return []

        def at_point(point, candidates):
            attached = []
            for index, part in candidates.items():
                if (_start_point(part) - point).Length <= tolerance:
                    attached.append((index, part))
                if (_start_point(part.reversed()) - point).Length <= tolerance:
                    attached.append((index, part.reversed()))
            return attached

        def tangent(edge, parameter):
            direction = edge.tangentAt(parameter)
            return -direction if edge.Orientation == "Reversed" else direction

        pending = dict(enumerate(parts))
        seam = _start_point(eshape)
        starts = at_point(seam, pending)
        if starts:
            parameter = eshape.LastParameter if eshape.Orientation == "Reversed" else eshape.FirstParameter
        else:
            # A neighbouring face may split at a seam with a different parameter origin.
            seam = _start_point(parts[0])
            starts = at_point(seam, pending)
            parameter = eshape.Curve.parameter(seam)
        direction = tangent(eshape, parameter)
        first = []
        for index, part in starts:
            at = part.LastParameter if part.Orientation == "Reversed" else part.FirstParameter
            local = tangent(part, at)
            if local.dot(direction) > .99 * local.Length * direction.Length:
                first.append((index, part))
        if len(first) != 1:
            return []
        index, part = first[0]
        del pending[index]
        ordered = [part]
        while pending:
            matches = at_point(_start_point(ordered[-1].reversed()), pending)
            if len(matches) != 1:
                return []
            index, part = matches[0]
            del pending[index]
            ordered.append(part)
        if (_start_point(ordered[-1].reversed()) - seam).Length > tolerance:
            return []
        return ordered

    def _pieces_on(self, fshape, eshape, reach=1e-4):
        """Edges of a built face lying within `reach` mm of a given XT edge, ordered start -> end."""
        out = []
        start = _start_point(eshape)
        c = eshape.Curve
        box = eshape.BoundBox
        box.enlarge(max(1e-3, reach))
        for fe in fshape.Edges:
            m = fe.valueAt(0.5 * (fe.FirstParameter + fe.LastParameter))
            if not box.isInside(m) or eshape.distToShape(Part.Vertex(m))[0] > reach:
                continue
            if fe.Length < min(1e-4, 0.5 * eshape.Length):
                continue  # degenerate, or a crumb no longer than the reach of the test above
            if fe.isSeam(fshape) if hasattr(fe, "isSeam") else False:
                continue
            out.append(fe)
        if len(out) < 2:
            return out
        if eshape.isClosed():
            try:
                return self._order_closed_pieces(eshape, out, reach)
            except Exception:
                return []  # Keep the original edge when no complete oriented chain is proven.
        # orient each piece along the XT edge and sort by distance travelled
        period = c.period() if hasattr(c, "isPeriodic") and c.isPeriodic() else 0.0
        middle = 0.5 * (eshape.FirstParameter + eshape.LastParameter)

        def along(point):
            t = c.parameter(point)
            if period:                    # an arc that runs over the circle's own start
                t += period * round((middle - t) / period)
            return -t if eshape.Orientation == "Reversed" else t

        ordered = []
        for fe in out:
            a, b = _start_point(fe), _start_point(fe.reversed())
            try:
                key_a, key_b = along(a), along(b)
            except Exception:
                key_a, key_b = (a - start).Length, (b - start).Length
            forward = key_b > key_a
            ordered.append((min(key_a, key_b), fe if forward else fe.reversed()))
        ordered.sort(key=lambda x: x[0])
        return [pc for _, pc in ordered]

    def _propagate_splits(self, built):
        """If face repair split a shared edge in one face, give the neighbouring
        face the same pieces, so the two faces share identical edges."""
        users = {}
        split = set()
        for item in built:
            eids = set(self._face_edge_ids(item[0]))
            for eid in eids:
                users.setdefault(eid, []).append(item)
            # one built edge per XT edge means no edge of this face was split
            if len(item[1].Edges) > len(eids):
                split.add(id(item))
        rebuild = set()
        for eid, items in users.items():
            if len(items) != 2 or eid in self._edge_override:
                continue
            if id(items[0]) not in split and id(items[1]) not in split:
                continue
            eshape = self._edge.get(eid)
            if eshape is None:
                continue
            reach = max(1e-4, (self.node(eid).get("tolerance") or 0.0) * MM * 1.5)     # as in edge_shape
            counts = [self._pieces_on(fs, eshape, reach) for _, fs in items]
            n = [len(x) for x in counts]
            if n[0] == n[1] or min(n) == 0:
                continue
            k = 0 if n[0] > n[1] else 1
            if n[1 - k] != 1:
                continue
            self._edge_override[eid] = counts[k]
            rebuild.add(id(items[1 - k]))
        for item in built:
            if id(item) in rebuild:
                try:
                    item[1] = self.face_shape(item[0])
                    self.log.info("face %d rebuilt with split edges" % item[0]["node_id"])
                except Exception as exc:
                    self.log.warn("face %d: rebuild with split edges failed: %s" % (
                        item[0]["node_id"], exc))

    def _enclosed_voids(self, body, shells, shape):
        """Restore voids when sewing turned each closed boundary into a positive solid."""
        material = set()
        voids = set()
        for faces in shells:
            pair = {(face.get("shell"), face.get("front_shell")) for face in faces}
            if len(pair) != 1:
                return shape
            back, front = (self.node(key) for key in pair.pop())
            if back is None or front is None or back.get("body") != body.index:
                return shape
            solid = self.node(back.get("region"))
            void = self.node(front.get("region"))
            if (solid is None or solid.get("type") != "S" or solid.get("body") != body.index
                    or void is None or void.get("type") != "V" or void.get("body") != body.index):
                return shape
            material.add(solid.index)
            voids.add(void.index)
        if len(material) != 1 or len(voids) != len(shells):
            return shape
        # A single material region borders the exterior and each enclosed void.
        # Disjoint lumps, touching shells and nested material islands cannot pass
        # the resulting solid, shell, face and volume checks together.
        outer, *holes = sorted(shape.Solids, key=lambda so: so.Volume, reverse=True)
        if not all(outer.BoundBox.isInside(hole.BoundBox) for hole in holes):
            return shape
        try:
            cut = outer.cut(holes)
            expected = outer.Volume - sum(hole.Volume for hole in holes)
            if (len(cut.Solids) == 1 and len(cut.Shells) == len(shells)
                    and len(cut.Faces) == len(shape.Faces) and cut.isValid()
                    and abs(cut.Volume - expected) <= max(1.e-8, outer.Volume * 1.e-10)):
                return cut.Solids[0]
        except Part.OCCError:
            pass
        # OCC's volume of a spline face can be off by more than that check allows. The stored shells
        # are the boundary already: put them in one solid, the inner ones turned inside out.
        try:
            inner = [hole.Shells[0].copy() for hole in holes]
            for shell in inner:
                shell.reverse()
            solid = Part.makeSolid(Part.Compound([outer.Shells[0]] + inner))
            if (len(solid.Shells) == len(shells) and len(solid.Faces) == len(shape.Faces)
                    and solid.isValid() and 0 < solid.Volume < outer.Volume):
                return solid
        except Part.OCCError:
            pass
        return shape

    @staticmethod
    def _least_damaged(solid, shell):
        """ShapeFix can break a good face (a flat one whose hole touches its edge is no longer drawn).
        Return the solid of the shell as it was sewn when that has fewer broken faces."""
        try:
            plain = Part.Solid(shell)
            broken = [sum(1 for f in s.Faces if not f.isValid()) for s in (solid, plain)]
            if plain.isClosed() and len(plain.Faces) == len(solid.Faces) and broken[1] < broken[0]:
                return plain
        except Part.OCCError:
            pass
        return solid

    def _assemble(self, faces, body_type, gap=None):
        """The faces joined into a solid. FreeCAD's sewShape() ignores the tolerance it is given and joins only what
        is within 1e-6 mm; `gap` sews wider, on a copy scaled down so that the gap is 1e-6 (HANDLE: the corners
        of two faces 8e-6 mm apart left the whole body open)."""
        comp = Part.Compound(faces)
        sewn = comp.copy()
        try:
            if gap:
                sewn.scale(1e-6 / gap)
            sewn.sewShape(self.sew_tol)
            if gap:
                sewn.scale(gap / 1e-6)
        except Exception as exc:
            self.log.warn("sewing failed: %s" % exc)
        shells = sewn.Shells
        if not shells and sewn.Faces:
            try:
                sh = Part.Shell(sewn.Faces)
                if sh.isClosed():
                    shells = [sh]
            except Exception:
                pass
        if body_type == 2 or not shells:
            # sheet / wire bodies, or nothing sewed
            return sewn, "sheet"
        solids = []
        open_shells = []
        for sh in shells:
            sewn_shell = sh
            try:
                fix = Part.ShapeFix.Shell(sh)
                fix.perform()
                sh = fix.shell()
            except Exception:
                pass
            if not sh.isClosed():
                open_shells.append(sh)
                continue
            try:
                so = Part.Solid(sh)
                fs = Part.ShapeFix.Solid(so)
                fs.perform()
                so = fs.solid()
                if not so.isValid():
                    so = self._least_damaged(so, sewn_shell)
                solids.append(so)
            except Exception as exc:
                self.log.warn("solid creation failed: %s" % exc)
                open_shells.append(sh)
        in_shell = {}
        for sh in shells:
            for g in sh.Faces:
                in_shell.setdefault(g.hashCode(), []).append(g)
        loose = [f for f in sewn.Faces
                 if not any(f.isSame(g) for g in in_shell.get(f.hashCode(), ()))]
        if open_shells or loose:
            self.log.warn("%d open shell(s): result is not a closed solid" % (len(open_shells) + len(loose)))
        if solids and not open_shells and not loose:
            lumps = [x for x in solids if x.Volume > 0]
            voids = [x for x in solids if x.Volume < 0]
            if voids and lumps:
                result = lumps[0] if len(lumps) == 1 else Part.Compound(lumps)
                for vd in voids:
                    vd.reverse()
                    result = result.cut(vd)
                return result, "solid"
            if len(solids) == 1:
                so = solids[0]
                if so.Volume < 0:
                    so.reverse()
                return so, "solid"
            return Part.Compound(solids), "solid"
        return Part.Compound(solids + open_shells + loose), "partial"


def build_all(transmit, log=None, sew_tolerance=0.01):
    """Build every face-bearing body. Returns (list of (shape, kind, body_node), builder)."""
    b = Builder(transmit, log=log, sew_tolerance=sew_tolerance)
    out = []
    for body, shells in b.bodies():
        try:
            shape, kind = b.build_body(body, shells)
            shape, pieces = threadturns.split(shape, b.log) if kind == "solid" else (shape, None)
            if pieces and b.last_appearance["faces"]:
                b.last_appearance["faces"] = [c for c, n in zip(b.last_appearance["faces"], pieces) for _ in range(n)]
            out.append((shape, kind, body))
            b.appearances.append(b.last_appearance)
        except Exception as exc:
            b.log.warn("body %s failed: %s" % (body.index if body else "?", exc))
    return out, b
