# SPDX-License-Identifier: LGPL-2.1-or-later
"""Change a full-turn (360 degree) Revolve of an imported SOLIDWORKS part to a partial turn, without SOLIDWORKS.

A full turn is stored as rings: every face is bounded by circles around the axis and has no vertices. The
partial turn keeps every surface and ring circle, trims each ring to an arc from the sketch half-plane (phase 0)
to the new angle, and closes the solid with two planar end faces through the axis. Profile segments that meet
the axis (discs and cone tips) become pie-shaped faces that share one vertex on the axis, and the stretch of
profile along the axis becomes one edge shared by the two end faces.

The sketch half-plane and the turn direction are not stored in the full turn, so each of the four candidates
(two half-planes in the sketch plane, two directions) is built, and the caller keeps the one whose vertices and
circles equal the solid FreeCAD rebuilt (see native_revolve_sector_save). The feature history keeps the angle
(D1 and its two copies) and the 3D end of its angular dimension, the keyword index shows the new value, the
bounds caches follow the new solid, and the rollback states and display cache are dropped."""

from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
from math import atan2, cos, degrees, fsum, isfinite, pi, sin, sqrt, tau
import re
from struct import pack, pack_into, unpack_from

from . import native_pad_stretch as ps
from .native_pad_stretch import Refused, require

HISTORY, PARTITION, KEYWORDS, DISPLAY = ps.HISTORY, ps.PARTITION, ps.KEYWORDS, ps.DISPLAY
TOL = 1e-9          # metres
VERSION_2025 = 18000
CAP_EPOCHS = (89, 2)    # SWEntUnchanged offsets over BODY_MATCH of the start and end faces (measured partial turns)
COLOUR = "SDL/TYSA_COLOUR"
# Angle record layouts: (shift of the dimension ends and D1 copies after D1). 2025 = 0; older saves (seen in a 2018
# format part, bearing_608) put every field after D1 one byte earlier.
LAYOUTS = {"2025": 0, "older": -1}


def older_layouts():
    """Post-0.5.0 trial switch (preference NativeRevolveOlderLayouts, off by default): full turns saved before
    SOLIDWORKS 2025, and faces that carry a colour."""
    try:
        import FreeCAD as App
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(
            "NativeRevolveOlderLayouts", False)
    except Exception:
        return False


def _shift(history, q):
    """The layout of the angle record whose D1 is at q: the shift whose two copies equal D1."""
    a, = unpack_from("<d", history, q)
    found = [d for d in LAYOUTS.values()
             if all(unpack_from("<d", history, q + o + d)[0] == a for o in (514, 538))]
    require(len(found) == 1, "The Revolve angle copies disagree")
    return found[0]


# ---------------------------------------------------------------------------------------------- vector helpers
def _dot(a, b):
    return fsum(x * y for x, y in zip(a, b))


def _sub(a, b):
    return [x - y for x, y in zip(a, b)]


def _add(*vs):
    return [fsum(c) for c in zip(*vs)]


def _mul(s, v):
    return [s * x for x in v]


def _cross(a, b):
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def _norm(v):
    return sqrt(_dot(v, v))


def _unit(v):
    n = _norm(v)
    require(n > 1e-12, "Degenerate direction")
    return [x / n for x in v]


def _sign(c):
    return 1 if c == "+" else -1


# ---------------------------------------------------------------------------------------------- the full turn
class Turn:
    """The full-turn solid: its axis and its profile, read from the rings."""

    def __init__(self, graph, codec):
        self.graph, self.codec = graph, codec
        nodes = graph.nodes
        self.body, = [i for i, n in nodes.items() if n.kind == 12] or [None]
        require(self.body is not None, "Expected one body")
        require(not any(n.kind == 18 for n in nodes.values()), "The solid has vertices: it is not a full turn")
        require(not any(n.kind in (30, 32, 33, 34, 35, 36, 37, 38, 40, 41, 53, 55, 56, 57, 58, 59, 60, 124, 133, 134)
                        for n in nodes.values()), "The solid has geometry other than circles, planes, cylinders, "
                                                  "cones and tori")
        circles = [i for i, n in nodes.items() if n.kind == 31]
        require(circles, "No rings")
        c0 = circles[0]
        self.origin = list(self.v(c0, "centre"))
        self.d = _unit(self.v(c0, "normal"))
        for c in circles:
            n = self.v(c, "normal")
            require(abs(abs(_dot(n, self.d)) - 1) < 1e-12, "The rings do not share one axis")
            off = _sub(self.v(c, "centre"), self.origin)
            require(_norm(_cross(off, self.d)) < TOL, "A ring is off the axis")
        self.faces = [i for i, n in nodes.items() if n.kind == 14]
        self.shells = [i for i, n in nodes.items() if n.kind == 13]

    def v(self, index, field):
        return self.graph.value(self.graph.nodes[index], field)

    def t(self, index, field):
        return self.graph.value(self.graph.nodes[index], field).target

    def kind(self, index):
        return self.graph.nodes[index].kind

    def coords(self, point):
        """(axial, radial) profile coordinates of a model point."""
        off = _sub(point, self.origin)
        a = _dot(off, self.d)
        return a, _norm(_sub(off, _mul(a, self.d)))

    def profile(self):
        """Profile segments, one per face: (face, [(ring fin, (a, r)), ...], end on the axis or None, kind, data)."""
        segments = []
        for face in self.faces:
            loops, loop = [], self.t(face, "loop")
            while loop:
                loops.append(loop)
                require(len(loops) <= 2, "A face has more than two rings")
                loop = self.t(loop, "next")
            rings = []
            for loop in loops:
                fin = self.t(loop, "fin")
                require(self.t(fin, "forward") == fin and not self.t(fin, "vertex"), "A loop is not one ring")
                curve = self.t(self.t(fin, "edge"), "curve")
                require(self.kind(curve) == 31, "A ring is not a circle")
                a, r = self.coords(self.v(curve, "centre"))
                require(r < TOL, "A ring centre is off the axis")
                rings.append((fin, (a, self.v(curve, "radius"))))
            surface = self.t(face, "surface")
            sk = self.kind(surface)
            apex = None
            if len(rings) == 1:
                (fin, (a, r)), = rings
                if sk == 50:
                    require(abs(abs(_dot(self.v(surface, "normal"), self.d)) - 1) < 1e-12,
                            "A one-ring plane is not square to the axis")
                    apex = (_dot(_sub(self.v(surface, "pvec"), self.origin), self.d), 0.)
                    require(abs(apex[0] - a) < TOL, "A one-ring plane is off its ring")
                elif sk == 52:
                    ap, rp = self.coords(self.v(surface, "pvec"))
                    require(rp < TOL, "A cone is off the axis")
                    radius = self.v(surface, "radius")
                    slope = self.v(surface, "sin_half_angle") / self.v(surface, "cos_half_angle")
                    require(abs(a - ap) > TOL and slope > 1e-9, "Unsupported cone tip")
                    s = (r - radius) / ((a - ap) * slope)
                    require(abs(abs(s) - 1) < 1e-6, "A cone disagrees with its ring")
                    apex = (ap - radius / (s * slope), 0.)
                else:
                    require(False, "A one-ring face that is not a disc or a cone tip")
            segments.append((face, rings, apex, sk, surface))
        return segments


# ---------------------------------------------------------------------------------------------- the sector
class Sector:
    """Build the partial turn on a decoded copy of the full-turn graph."""

    def __init__(self, graph, codec, xt):
        self.graph, self.codec, self.xt = graph, codec, xt
        self.turn = Turn(graph, codec)
        self.body = self.turn.body
        self.next_index = max(graph.nodes) + 16
        self.local_id = self.value(self.body, "highest_node_id")

    # graph access -------------------------------------------------------------------------------------------
    def value(self, index, field):
        return self.graph.value(self.graph.nodes[index], field)

    def put(self, index, field, value):
        self.graph.set_value(self.graph.nodes[index], field, value)

    def target(self, index, field):
        return self.value(index, field).target

    def link(self, index, field, dest):
        self.put(index, field, self.codec["Reference"](dest))

    def new(self, kind, **record):
        graph = self.graph
        if kind not in graph.schemas:
            require(kind in (18, 29, 30), "Unexpected new record type %d" % kind)
            reader = self.xt._Reader(b"\xff", True)
            fields = tuple(self.xt._read_schema(reader, kind, True))
            require(reader.p == 1, "Unknown base schema for a new record")
            graph.schemas[kind] = self.codec["Schema"](fields, b"\xff")
        values = []
        for field, fmt, count, transmitted in graph.schemas[kind].fields:
            require(count == 1 and transmitted, "Unknown variable field in a new record")
            value = record.pop(field, None)
            if field == "node_id":
                self.local_id += 1
                value = self.local_id
            if fmt == "p":
                value = self.codec["Reference"](value or 0)
            elif fmt == "c":
                require(value in ("+", "-"), "Missing orientation on a new record")
            elif fmt == "v":
                require(value is not None and len(value) == 3, "Missing vector on a new record")
                value = [float(x) for x in value]
            elif value is None:
                require(fmt == "f" and field == "tolerance", "Missing field %s in a new record" % field)
            values.append(value)
        require(not record, "Unknown fields %s" % sorted(record))
        index = self.next_index
        self.next_index += 1
        graph.nodes[index] = self.codec["Node"](kind, self.codec["Reference"](index), None, values)
        return index

    def prepend(self, owner, head, previous, following, item):
        old = self.target(owner, head)
        self.link(item, following, old)
        if old:
            self.link(old, previous, item)
        self.link(owner, head, item)

    def close_loop(self, boundary, fins):
        self.link(boundary, "fin", fins[0])
        for i, fin in enumerate(fins):
            self.link(fin, "loop", boundary)
            self.link(fin, "backward", fins[i - 1])
            self.link(fin, "forward", fins[(i + 1) % len(fins)])

    # geometry ----------------------------------------------------------------------------------------------
    def point(self, a, r, phase):
        t = self.turn
        e = _add(_mul(cos(phase), self.u), _mul(sin(phase), self.w))
        return _add(t.origin, _mul(a, t.d), _mul(r, e))

    def radial(self, phase):
        return _add(_mul(cos(phase), self.u), _mul(sin(phase), self.w))

    def tangent(self, phase):
        return _add(_mul(-sin(phase), self.u), _mul(cos(phase), self.w))

    # build -------------------------------------------------------------------------------------------------
    def build(self, u, turn_sign, angle):
        """Trim the turn to `angle` radians, from half-plane u, turning right-handed about turn_sign * axis."""
        t = self.turn
        require(0 < angle < tau - 1e-9, "The new angle must be a partial turn")
        require(abs(_dot(u, t.d)) < 1e-12 and abs(_norm(u) - 1) < 1e-12, "Bad half-plane")
        self.angle = angle
        self.k = _mul(turn_sign, t.d)
        self.u = list(u)
        self.w = _cross(self.k, self.u)
        body = self.body
        segments = self.segments = t.profile()
        ends = (0., angle)

        # profile points: rings (r > 0) and axis points
        key = lambda a, r: (round(a / TOL), round(r / TOL))
        points = {}         # key -> (a, r)
        ring_fins = defaultdict(list)
        for face, rings, apex, _, _ in segments:
            for fin, (a, r) in rings:
                require(r > 1e-7, "A ring of zero radius")
                points.setdefault(key(a, r), (a, r))
                ring_fins[key(a, r)].append(fin)
            if apex is not None:
                points.setdefault(key(*apex), apex)
        on_axis = [k for k, (a, r) in points.items() if r == 0.]
        require(len(on_axis) in (0, 2), "Expected the profile to meet the axis along one stretch")
        for k, fins in ring_fins.items():
            require(len(fins) == 2 and len({self.target(f, "edge") for f in fins}) == 1,
                    "A ring is not shared by exactly two faces")

        # vertices: two per ring (start, end), one per axis point
        vertex = {}
        for k, (a, r) in points.items():
            for end, phase in enumerate(ends):
                if r == 0. and end == 1:
                    vertex[k, 1] = vertex[k, 0]
                    continue
                v = self.new(18, owner=body)
                p = self.new(29, owner=v, pvec=self.point(a, r, phase))
                self.link(v, "point", p)
                self.prepend(body, "vertex", "previous", "next", v)
                self.prepend(body, "boundary_point", "previous", "next", p)
                vertex[k, end] = v
        self.vertex, self.points = vertex, points

        incident = defaultdict(list)
        cap_fins = ({}, {})         # per end: start vertex -> fin, for the end faces' loops
        spare_loops = []
        edge_owner = self.target(self.target(next(iter(ring_fins.values()))[0], "edge"), "owner")

        def cap_edge(end, x, y, face_kind, surface):
            """A new edge on end face `end` from profile point x to y; returns (wall fin, end-face fin)."""
            phase = ends[end]
            px, py = self.point(*points[x], phase), self.point(*points[y], phase)
            require(_norm(_sub(px, py)) > 1e-9, "Degenerate profile segment")
            e = self.new(16, owner=edge_owner)
            if face_kind == 54:
                curve = self.arc(e, surface, px, py, phase)
            else:
                curve = self.new(30, owner=e, sense="+", pvec=px, direction=_unit(_sub(py, px)))
            self.prepend(body, "edge", "previous", "next", e)
            self.prepend(body, "boundary_curve", "previous", "next", curve)
            self.link(e, "curve", curve)
            wall = self.new(17, edge=e, vertex=vertex[y, end], sense="+")
            cap = self.new(17, edge=e, vertex=vertex[x, end], sense="-", other=wall)
            self.link(wall, "other", cap)
            self.link(e, "fin", wall)
            incident[vertex[y, end]].append(wall)
            incident[vertex[x, end]].append(cap)
            require(y not in cap_fins[end], "Forked end-face boundary")
            cap_fins[end][y] = (x, cap)
            return wall

        for face, rings, apex, sk, surface in segments:
            (fin_p, (a, r)), *rest = rings
            p = key(a, r)
            c = self.target(self.target(fin_p, "edge"), "curve")
            # the fin keeps its direction along the ring: with or against the turn
            along = _sign(self.value(fin_p, "sense")) * _sign(self.value(c, "sense")) * _dot(self.value(c, "normal"),
                                                                                              self.k) > 0
            if rest:
                (fin_q, (aq, rq)), = rest
                q = key(aq, rq)
                cq = self.target(self.target(fin_q, "edge"), "curve")
                along_q = _sign(self.value(fin_q, "sense")) * _sign(self.value(cq, "sense")) * _dot(
                    self.value(cq, "normal"), self.k) > 0
                require(along_q != along, "The two rings of a face run the same way")
            else:
                fin_q, q = None, key(*apex)
            first = self.target(face, "loop")
            second = self.target(first, "next")
            if second:
                spare_loops.append(second)
                self.link(first, "next", 0)
            ring_end, other_end = (1, 0) if along else (0, 1)
            self.link(fin_p, "vertex", vertex[p, ring_end])
            incident[vertex[p, ring_end]].append(fin_p)
            fins = [fin_p, cap_edge(ring_end, p, q, sk, surface)]
            if fin_q is not None:
                self.link(fin_q, "vertex", vertex[q, other_end])
                incident[vertex[q, other_end]].append(fin_q)
                fins.append(fin_q)
            fins.append(cap_edge(other_end, q, p, sk, surface))
            self.close_loop(first, fins)

        # the axis edge, shared by the two end faces
        if on_axis:
            ka, kb = on_axis
            arrive = [k for k in on_axis if k in {x for x, _ in cap_fins[0].values()}]
            require(len(arrive) == 1, "The start face does not reach the axis once")
            # end face 0: the chain arrives at `start` (a cap fin ends there) and leaves along the axis
            start = arrive[0]
            stop = kb if start == ka else ka
            pa, pb = self.point(*points[start], 0.), self.point(*points[stop], 0.)
            e = self.new(16, owner=edge_owner)
            line = self.new(30, owner=e, sense="+", pvec=pa, direction=_unit(_sub(pb, pa)))
            self.prepend(body, "edge", "previous", "next", e)
            self.prepend(body, "boundary_curve", "previous", "next", line)
            self.link(e, "curve", line)
            f0 = self.new(17, edge=e, vertex=vertex[stop, 0], sense="+")      # start face: start -> stop
            f1 = self.new(17, edge=e, vertex=vertex[start, 1], sense="-", other=f0)   # end face: stop -> start
            self.link(f0, "other", f1)
            self.link(e, "fin", f0)
            incident[vertex[stop, 0]].append(f0)
            incident[vertex[start, 1]].append(f1)
            require(start not in cap_fins[0] and stop not in cap_fins[1] and
                    stop in {x for x, _ in cap_fins[1].values()}, "The axis stretch is not on the boundary")
            cap_fins[0][start] = (stop, f0)
            cap_fins[1][stop] = (start, f1)

        self.chain = dict(cap_fins[0])
        self.segment_of = {}
        for face, rings, apex, sk, surface in segments:
            keys = [key(*ar) for _, ar in rings] + ([key(*apex)] if apex is not None else [])
            self.segment_of[frozenset(keys)] = (face, sk, surface)
        self.walls = list(self.turn.faces)

        # the two end faces
        wall = self.turn.faces[0]
        shell, front = self.target(wall, "shell"), self.target(wall, "front_shell")
        self.caps = []
        for end, phase in enumerate(ends):
            face = self.new(14, shell=shell, front_shell=front, sense="+" if end else "-")
            surface = self.new(50, owner=face, sense="+", pvec=self.turn.origin, normal=self.tangent(phase),
                               x_axis=_mul(-1, self.radial(phase)))
            self.link(face, "surface", surface)
            self.prepend(body, "boundary_surface", "previous", "next", surface)
            self.prepend(shell, "face", "previous", "next", face)
            self.prepend(front, "front_face", "previous_front", "next_front", face)
            boundary = spare_loops.pop() if spare_loops else self.new(15)
            self.link(boundary, "face", face)
            self.link(boundary, "next", 0)
            self.link(face, "loop", boundary)
            begin = here = next(iter(cap_fins[end]))
            fins = []
            while True:
                here, fin = cap_fins[end][here]
                fins.append(fin)
                if here == begin:
                    break
                require(len(fins) <= len(cap_fins[end]), "Open end-face boundary")
            require(len(fins) == len(cap_fins[end]), "The end face is more than one loop")
            self.close_loop(boundary, fins)
            self.caps.append(face)
        for index in spare_loops:
            del self.graph.nodes[index]
        for v, fins in incident.items():
            self.link(v, "fin", fins[0])
            for fin, following in zip(fins, (*fins[1:], 0)):
                self.link(fin, "next_at_vx", following)
        self.put(body, "highest_node_id", self.local_id)
        return self

    def profile_chain(self):
        """[(profile point key, (next key, fin))] around the profile, in the start face's order."""
        begin = here = next(iter(self.chain))
        out = []
        while True:
            out.append((here, self.chain[here]))
            here = self.chain[here][0]
            if here == begin:
                return out

    def _torus_centre(self, surface):
        t = self.turn
        return _dot(_sub(self.value(surface, "centre"), t.origin), t.d), self.value(surface, "major_radius")

    def profile_samples(self, x, y, count=24):
        """Points of the profile from x towards y (y excluded), in (axial, radial) coordinates."""
        p0, p1 = self.points[x], self.points[y]
        _, sk, surface = self.segment_of.get(frozenset((x, y)), (None, 30, None))
        if sk != 54:
            return [p0]
        c = self._torus_centre(surface)
        a0 = atan2(p0[1] - c[1], p0[0] - c[0])
        a1 = atan2(p1[1] - c[1], p1[0] - c[0])
        span = (a1 - a0 + pi) % tau - pi       # the short way
        minor = self.value(surface, "minor_radius")
        return [(c[0] + minor * cos(a0 + span * i / count), c[1] + minor * sin(a0 + span * i / count))
                for i in range(count)]

    def profile_middle(self, face):
        for ends, (f, sk, surface) in self.segment_of.items():
            if f == face:
                x, y = tuple(ends)
                if sk == 54:
                    samples = self.profile_samples(x, y, 2)
                    return samples[1]
                p0, p1 = self.points[x], self.points[y]
                return ((p0[0] + p1[0]) / 2, (p0[1] + p1[1]) / 2)
        raise Refused("A face has no profile segment")

    def arc(self, edge, torus, px, py, phase):
        """The torus profile arc in the end plane at `phase`, the short way from px to py."""
        t = self.turn
        centre_axial = _dot(_sub(self.value(torus, "centre"), t.origin), t.d)
        require(_norm(_cross(_sub(self.value(torus, "centre"), t.origin), t.d)) < TOL, "A torus is off the axis")
        major, minor = self.value(torus, "major_radius"), self.value(torus, "minor_radius")
        m = self.point(centre_axial, major, phase)
        require(all(abs(_norm(_sub(p, m)) - minor) < 1e-8 for p in (px, py)), "A torus disagrees with its rings")
        plane = self.tangent(phase)
        turn = _dot(_cross(_sub(px, m), _sub(py, m)), plane)
        require(abs(turn) > 1e-12 * minor * minor, "A half-circle profile arc is ambiguous")
        normal = plane if turn > 0 else _mul(-1, plane)
        return self.new(31, owner=edge, sense="+", centre=m, normal=normal, x_axis=_unit(_sub(px, m)), radius=minor)


# ---------------------------------------------------------------------------------------------- checks
def check(graph):
    """Structural checks of the sector: loops close, edges pair, vertices match their fins, Euler holds."""
    nodes, value = graph.nodes, graph.value
    t = lambda i, f: value(nodes[i], f).target
    kinds = defaultdict(list)
    for i, n in nodes.items():
        kinds[n.kind].append(i)
    pos = {v: value(nodes[t(v, "point")], "pvec") for v in kinds[18]}
    fins = set()
    for face in kinds[14]:
        loop = t(face, "loop")
        require(t(loop, "face") == face and not t(loop, "next"), "A face is not one loop")
        first = fin = t(loop, "fin")
        count = 0
        while True:
            require(t(fin, "loop") == loop and t(t(fin, "forward"), "backward") == fin, "Broken loop")
            fins.add(fin)
            other = t(fin, "other")
            require(t(other, "other") == fin and t(other, "edge") == t(fin, "edge") and
                    value(nodes[other], "sense") != value(nodes[fin], "sense"), "Broken edge pair")
            prev_v = t(t(fin, "backward"), "vertex")
            require(t(other, "vertex") == prev_v, "A fin does not start where the previous one ends")
            edge = t(fin, "edge")
            curve = t(edge, "curve")
            for v in (t(fin, "vertex"), prev_v):
                require(_on_curve(graph, curve, pos[v]), "A vertex is off its edge")
                require(_on_surface(graph, t(face, "surface"), pos[v]), "A vertex is off its face")
            count += 1
            fin = t(fin, "forward")
            if fin == first:
                break
            require(count < 10000, "Endless loop")
    require(fins == set(kinds[17]), "Fins outside the face loops")
    for v in kinds[18]:
        seen, fin = [], t(v, "fin")
        while fin:
            require(t(fin, "vertex") == v and fin not in seen, "Broken vertex fin list")
            seen.append(fin)
            fin = t(fin, "next_at_vx")
        require(len(seen) == sum(t(f, "vertex") == v for f in kinds[17]), "A vertex misses some of its fins")
    V, E, F = len(kinds[18]), len(kinds[16]), len(kinds[14])
    require(V - E + F == 2, "Euler check failed (%d - %d + %d)" % (V, E, F))
    return V, E, F


def _on_curve(graph, curve, p):
    n, value = graph.nodes[curve], graph.value
    if n.kind == 30:
        off = _sub(p, value(n, "pvec"))
        return _norm(_cross(off, value(n, "direction"))) < 1e-8
    c, normal, r = value(n, "centre"), value(n, "normal"), value(n, "radius")
    off = _sub(p, c)
    return abs(_dot(off, normal)) < 1e-8 and abs(_norm(off) - r) < 1e-8


def _on_surface(graph, surface, p):
    n, value = graph.nodes[surface], graph.value
    if n.kind == 50:
        return abs(_dot(_sub(p, value(n, "pvec")), value(n, "normal"))) < 1e-8
    if n.kind in (51, 52):
        axis = value(n, "axis")
        off = _sub(p, value(n, "pvec"))
        h = _dot(off, axis)
        rho = _norm(_sub(off, _mul(h, axis)))
        if n.kind == 51:
            return abs(rho - value(n, "radius")) < 1e-8
        s, c = value(n, "sin_half_angle"), value(n, "cos_half_angle")
        return min(abs(rho - (value(n, "radius") + sign * h * s / c)) for sign in (1, -1)) < 1e-8
    if n.kind == 54:
        axis = value(n, "axis")
        off = _sub(p, value(n, "centre"))
        h = _dot(off, axis)
        rho = _norm(_sub(off, _mul(h, axis)))
        return abs(sqrt((rho - value(n, "major_radius")) ** 2 + h * h) - value(n, "minor_radius")) < 1e-8
    return False


def _normal(graph, surface, p):
    """The surface's own normal at p, before the face and surface senses (outward for cylinders, cones, tori)."""
    n, value = graph.nodes[surface], graph.value
    if n.kind == 50:
        return list(value(n, "normal"))
    axis = value(n, "axis")
    off = _sub(p, value(n, "pvec") if n.kind in (51, 52) else value(n, "centre"))
    e = _unit(_sub(off, _mul(_dot(off, axis), axis)))
    if n.kind == 51:
        return e
    if n.kind == 52:        # radius grows along the axis: the apex is on the -axis side
        s, c = value(n, "sin_half_angle"), value(n, "cos_half_angle")
        return _unit(_sub(_mul(c, e), _mul(s, axis)))
    return _unit(_sub(off, _mul(value(n, "major_radius"), e)))


def _fin_middle(graph, fin, pos):
    """(point, travel direction) half way along a fin."""
    nodes, value = graph.nodes, graph.value
    f = nodes[fin]
    other = nodes[value(f, "other").target]
    start, stop = pos[value(other, "vertex").target], pos[value(f, "vertex").target]
    curve = nodes[value(nodes[value(f, "edge").target], "curve").target]
    sign = _sign(value(f, "sense")) * _sign(value(curve, "sense"))
    if curve.kind == 30:
        return _mul(.5, _add(start, stop)), _mul(sign, value(curve, "direction"))
    c, n, r = value(curve, "centre"), _mul(sign, value(curve, "normal")), value(curve, "radius")
    x = _unit(_sub(start, c))
    y = _cross(n, x)
    span = atan2(_dot(_sub(stop, c), y), _dot(_sub(stop, c), x)) % tau
    half = span / 2
    p = _add(c, _mul(r * cos(half), x), _mul(r * sin(half), y))
    return p, _unit(_cross(n, _sub(p, c)))


def _inside_profile(sector, a, r):
    """Is (a, r) inside the profile region (polygon through the profile, arcs sampled)?"""
    poly = []
    for x, (y, _) in sector.profile_chain():
        poly.extend(sector.profile_samples(x, y))
    inside = False
    for (a0, r0), (a1, r1) in zip(poly, poly[1:] + poly[:1]):
        if (r0 > r) != (r1 > r) and a < a0 + (r - r0) * (a1 - a0) / (r1 - r0):
            inside = not inside
    return inside


def orientation(sector):
    """Every fin keeps its face on its left, seen from outside (the rule SOLIDWORKS' own full turns follow)."""
    graph = sector.graph
    nodes, value = graph.nodes, graph.value
    pos = {i: value(nodes[value(n, "point").target], "pvec") for i, n in nodes.items() if n.kind == 18}
    t = sector.turn
    middle = {face: sector.point(*sector.profile_middle(face), sector.angle / 2) for face in sector.walls}
    for face in sector.walls + sector.caps:
        loop = value(nodes[face], "loop").target
        first = fin = value(nodes[loop], "fin").target
        surface = value(nodes[face], "surface").target
        sense = _sign(value(nodes[face], "sense")) * _sign(value(nodes[surface], "sense"))
        while True:
            p, travel = _fin_middle(graph, fin, pos)
            left = _cross(_mul(sense, _normal(graph, surface, p)), travel)
            if face in middle:
                ok = _dot(left, _sub(middle[face], p)) > 0
            else:
                q = _add(p, _mul(1e-6 * max(1., _norm(_sub(p, t.origin)) * 1e3) / 1e3, _unit(left)))
                ok = _inside_profile(sector, *t.coords(q))
            require(ok, "A face of the partial turn would face inwards")
            fin = value(nodes[fin], "forward").target
            if fin == first:
                break


# ---------------------------------------------------------------------------------------------- bounds
def _extent(sector, direction):
    """Max of direction·p over the sector (exact for lines and arcs swept about the axis)."""
    t = sector.turn
    cd = _dot(direction, t.d)
    alpha, beta = _dot(direction, sector.u), _dot(direction, sector.w)
    phases = [0., sector.angle]
    star = atan2(beta, alpha) % tau
    if star <= sector.angle:
        phases.append(star)
    g = max(alpha * cos(f) + beta * sin(f) for f in phases)
    base = _dot(direction, t.origin)
    best = []
    for face, rings, apex, sk, surface in sector.segments:
        ends = [ar for _, ar in rings] + ([apex] if apex is not None else [])
        best.extend(cd * a + g * r for a, r in ends)
        if sk == 54:
            ca = _dot(_sub(sector.value(surface, "centre"), t.origin), t.d)
            major, minor = sector.value(surface, "major_radius"), sector.value(surface, "minor_radius")
            # the profile arc's extreme point in direction (cd, g) when it lies on the arc
            n = sqrt(cd * cd + g * g)
            if n > 0:
                cand = (ca + minor * cd / n, major + minor * g / n)
                p0, p1 = ends
                v0, v1, vc = (_sub(p0, (ca, major)), _sub(p1, (ca, major)), _sub(cand, (ca, major)))
                z = lambda a, b: a[0] * b[1] - a[1] * b[0]
                short = z(v0, v1)      # the arc runs the short way from p0 to p1 (see Sector.arc)
                inside = z(v0, vc) * short >= 0 and z(vc, v1) * short >= 0 and _dot(vc, _add(v0, v1)) > 0
                if inside and abs(short) > 0:
                    best.append(cd * cand[0] + g * cand[1])
    return base + max(best)


def sector_box(sector):
    high = [_extent(sector, [1. if i == j else 0. for j in range(3)]) for i in range(3)]
    low = [-_extent(sector, [-1. if i == j else 0. for j in range(3)]) for i in range(3)]
    return ps._box(high, low)


# ---------------------------------------------------------------------------------------------- history
def read_turn(history, version, older=False):
    """The single Revolve's angle record: (feature id, name, D1 offset, value, axis frame). Parts saved before
    SOLIDWORKS 2025 only with older (the NativeRevolveOlderLayouts trial)."""
    from .sldtree.archive import read_classes, read_names, read_scalars
    require(version == VERSION_2025 or older, "The full-turn writer knows the SOLIDWORKS 2025 layout only")
    classes = read_classes(history)
    owners = [p for p, k in classes if k == "moRevolution_c"]
    ends = [p for p, k in classes if k == "moRevEndSpec_c"]
    require(len(owners) == len(ends) == 1, "Expected one Revolve")
    begin, end = owners[0], ends[0]
    names = read_names(history)
    owner = [n for n in names if begin < n.offset < end and n.object_id]
    require(len(owner) == 1 and owner[0].offset == begin + 20, "The angle does not belong to the Revolve")
    axes = [p for p, k in classes if begin < p < end and k == "moLineRef_w"]
    require(len(axes) == 1 and history[end + 20:end + 72] == pack("<I24x2d8x", 1, .01, .01),
            "Unknown Revolve axis or end mode")
    length, *frame = unpack_from("<7d", history, end - 57)
    origin, direction = frame[:3], frame[3:]
    require(isfinite(length) and length > 0 and abs(_norm(direction) - 1) < 1e-12, "Invalid Revolve axis frame")
    kinds = [(p - end, k) for p, k in classes if end < p <= end + 820 and
             k in ("moDisplayAngularDim_c", "moFeatureDimHandle_c", "AngleDim_c", "moAngleParameter_c")]
    require([k for _, k in kinds] == ["moDisplayAngularDim_c", "moFeatureDimHandle_c", "AngleDim_c",
                                      "moAngleParameter_c"], "Unrecognized angular dimension chain")
    param = end + kinds[-1][0]
    label = [n for n in names if n.offset == param + 24 and n.value == "D1"]
    require(len(label) == 1, "The angle parameter is missing D1")
    values = [s for s in read_scalars(history, names) if s.name_offset == label[0].offset and s.offset == param + 56]
    require(len(values) == 1, "The Revolve D1 is missing")
    q = values[0].offset
    a, = unpack_from("<d", history, q)
    require(abs(a - tau) < 1e-12, "The Revolve is not a full turn")
    d = _shift(history, q)
    require(d == 0 or older, "The Revolve angle copies disagree")
    start, stop, centre = (unpack_from("<3d", history, q + o + d) for o in (32, 56, 80))
    require(all(abs(x - y) < 1e-12 for x, y in zip(start, stop)) and
            abs(_norm(_sub(start, centre)) - .001) < 1e-12 and
            _norm(_cross(_sub(centre, origin), direction)) < 1e-9, "Unknown angular dimension layout")
    return owner[0].object_id, owner[0].value, q, a, origin, direction


def write_history(history, q, angle, sign, direction):
    """D1 and its copies, and the moving end of the angle dimension turned by the new angle."""
    out = bytearray(history)
    d = _shift(history, q)
    pack_into("<d", out, q, angle)
    for o in (514, 538):
        pack_into("<d", out, q + o + d, angle)
    start, centre = unpack_from("<3d", history, q + 32 + d), unpack_from("<3d", history, q + 80 + d)
    radial = _sub(start, centre)
    k = _mul(sign, _unit(direction))
    tangent = _cross(k, radial)
    pack_into("<3d", out, q + 56 + d, *_add(centre, _mul(cos(angle), radial), _mul(sin(angle), tangent)))
    return bytes(out)


def write_keywords(keywords, feature_id, name, angle):
    head = ('<Feature id="%d" Name="%s" Type="Revolve"><Dimension Name="D1">' % (feature_id, name)).encode()
    found = [m for m in re.finditer(re.escape(head) + rb"(-?[0-9.]+)\xc2\xb0</Dimension>", keywords)]
    if len(found) != 1:
        return keywords
    value = Decimal(repr(degrees(angle))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP).normalize()
    a, b = found[0].span(1)
    return keywords[:a] + format(value, "f").encode() + keywords[b:]


# ---------------------------------------------------------------------------------------------- attributes
_FACE, _EPOCH, _DOWN = "FACE_ID_2001", "SWEntUnchanged", "DOWNSTREAM_FACE_ID"


def _name(graph, attribute):
    definition = graph.nodes[graph.value(attribute, "definition").target]
    return graph.value(graph.nodes[graph.value(definition, "identifier").target], "string")


def _owned(graph, owner):
    """{name: [field nodes]} of an owner's attribute chain."""
    out, index, previous = {}, graph.value(graph.nodes[owner], "attributes_groups").target, 0
    while index:
        node = graph.nodes[index]
        require(node.kind == 81 and graph.value(node, "owner").target == owner and
                graph.value(node, "previous").target == previous, "Broken attribute chain")
        name = _name(graph, node)
        require(name not in out, "Repeated face attribute")
        out[name] = [graph.nodes[r.target] if r.target else None for r in graph.value(node, "fields")]
        out[name + "#node"] = node
        previous, index = index, graph.value(node, "next").target
    return out


def apply_caps(graph, walls, caps, colour=False):
    """Give the two new end faces the producer, revision and epoch attributes of the Revolve's faces (and, with
    colour, the colour every one of them shares)."""
    value = graph.value
    body, = (i for i, n in graph.nodes.items() if n.kind == 12)
    stores = [_owned(graph, w) for w in walls]
    require(all(_FACE in s and _EPOCH in s for s in stores), "A face lacks its producer attributes")
    producers = {tuple(value(s[_FACE][2], "values")[:4]) for s in stores}
    require(len(producers) == 1, "The faces come from more than one feature")
    kind, feature, stamp, zero = producers.pop()
    require(kind == 74 and zero == 0, "Unknown face producer")
    revisions = [value(s[_FACE][3], "values")[0] for s in stores]
    axis_epoch = {value(s[_EPOCH][0], "values")[0] & 0xffff for s in stores}
    require(len(axis_epoch) == 1, "The faces disagree on the axis revision")
    axis_epoch = axis_epoch.pop()
    body_store = _owned(graph, body)
    match = value(body_store["BODY_MATCH"][0], "values")[0]
    sample = stores[0]
    names = [n for n in sample if not n.endswith("#node")]
    known = {_FACE, _EPOCH, _DOWN} | ({COLOUR} if colour else set())
    require(set(names) <= known, "Unknown face attribute %s" % sorted(set(names)))
    if COLOUR in names:
        shades = {tuple(tuple(value(f, "values")) if f is not None else None for f in s.get(COLOUR, ()))
                  for s in stores}
        require(len(shades) == 1 and all(COLOUR in s for s in stores), "The Revolve's faces differ in colour")

    # type chains: tail per definition
    tails = {}
    for name in names:
        definition = value(sample[name + "#node"], "definition").target
        family = [i for i, n in graph.nodes.items() if n.kind == 81 and value(n, "definition").target == definition]
        last = [i for i in family if not value(graph.nodes[i], "next_of_type").target]
        require(len(last) == 1, "Broken attribute type chain")
        tails[name] = graph.nodes[last[0]]
    index = max(graph.nodes)
    local_id = value(graph.nodes[body], "highest_node_id")
    reference, node_type = type(graph.nodes[body].identity), type(graph.nodes[body])
    changes = []

    def allocate(kind, length, fields):
        nonlocal index
        index += 1
        graph.nodes[index] = node_type(kind, reference(index), length, fields)
        return graph.nodes[index]

    def epoch(offset):
        word = ((match + offset) & 65535) << 16 | axis_epoch
        return word - (1 << 32) if word >= 1 << 31 else word

    for end in (1, 0):
        face = graph.nodes[caps[end]]
        require(not value(face, "attributes_groups").target, "The new face already has attributes")
        revision = max(revisions) + (1 if end else 2)
        payloads = {}
        for name in names:
            if name == _EPOCH:
                payloads[name] = ([epoch(CAP_EPOCHS[end])],)
            elif name == _FACE:
                payloads[name] = (None, None, [40, feature, stamp, 0, end, 0], [revision, 0])
            else:
                payloads[name] = tuple(None if f is None else list(value(f, "values")) for f in sample[name])
        previous = None
        for name in names:
            source = tails[name]
            fields = []
            kinds = [82] * len(payloads[name])
            if name not in (_FACE, _EPOCH):     # copied fields keep their own node type (colours are reals)
                kinds = [82 if f is None else f.kind for f in sample[name]]
            for data, kind in zip(payloads[name], kinds):
                fields.append(reference(0) if data is None else allocate(kind, len(data), [list(data)]).identity)
            local_id += 1
            new = allocate(81, len(fields), [local_id, value(source, "definition"), face.identity, reference(0),
                                             previous.identity if previous else reference(0), reference(0),
                                             source.identity, fields])
            changes.append((source, "next_of_type", new.identity))
            tails[name] = new
            changes.append((previous, "next", new.identity) if previous else (face, "attributes_groups", new.identity))
            previous = new
    for node, field, desired in changes:
        graph.set_value(node, field, desired)
    graph.set_value(graph.nodes[body], "highest_node_id", local_id)


# ---------------------------------------------------------------------------------------------- candidates
def candidates(active, history, angle, graph_codec, xt, hints=None, older=False):
    """Sectors of the full turn at `angle`: [(label, raw primary, sector, turn sign)].

    The start half-plane is not stored in a full turn. With hints (model points in metres, e.g. the vertices of
    FreeCAD's rebuilt solid) every radial direction of a hint is tried as the start, both ways round; without,
    the two directions square to the axis that the stored rings start from, and their opposites."""
    from copy import deepcopy
    _, _, _, _, origin, direction = read_turn(history, VERSION_2025, older)
    base = graph_codec["decode"](xt, active)
    require(base.encode(xt) == active, "The solid does not round-trip")
    probe = Turn(base, graph_codec)
    require(abs(abs(_dot(probe.d, direction)) - 1) < 1e-9, "The rings are not about the Revolve axis")
    # the sketch plane holds the axis; its half-planes are among +-x and +-(axis x x) of the stored rings
    starts = {tuple(round(x, 9) for x in probe.v(c, "x_axis")) for c, n in base.nodes.items() if n.kind == 31}
    require(len(starts) == 1, "The rings start in different directions")
    x0 = _unit(list(starts.pop()))
    require(abs(_dot(x0, probe.d)) < 1e-9, "The ring start is not square to the axis")
    y0 = _cross(probe.d, x0)
    halves = [("+x", x0), ("-x", _mul(-1, x0)), ("+y", y0), ("-y", _mul(-1, y0))]
    if hints is not None:
        halves = []
        for p in hints:
            off = _sub(p, probe.origin)
            radial = _sub(off, _mul(_dot(off, probe.d), probe.d))
            if _norm(radial) < 1e-6:
                continue
            e = _unit(radial)
            if not any(_norm(_sub(e, h)) < 1e-7 for _, h in halves):
                halves.append(("h%d" % len(halves), e))
        require(0 < len(halves) <= 8, "FreeCAD's solid does not show where the turn starts")
    found = []
    for label_u, u in halves:
        for sign in (1, -1):
            graph = deepcopy(base)
            try:
                sector = Sector(graph, graph_codec, xt).build(u, sign, angle)
                walls = [f for f in sector.turn.faces]
                apply_caps(graph, walls, sector.caps, colour=older)
                check(graph)
                orientation(sector)
                raw = graph.encode(xt)
                back = graph_codec["decode"](xt, raw)
                require(back.encode(xt) == raw, "The new solid does not round-trip")
            except Refused:
                raise
            except (KeyError, IndexError, TypeError, AttributeError) as exc:
                raise Refused("Unexpected full-turn structure (%s)" % type(exc).__name__) from exc
            found.append(("%s%d" % (label_u, sign), raw, sector, sign * (1 if _dot(probe.d, direction) > 0 else -1)))
    return found


def vertices_mm(sector):
    """Every vertex of the sector, once, in mm."""
    out, seen = [], set()
    for (k, end), v in sector.vertex.items():
        if v not in seen:
            seen.add(v)
            out.append(tuple(x * 1000. for x in sector.point(*sector.points[k], (0., sector.angle)[end])))
    return out


def circles_mm(sector):
    """Centres and radii of every circle of the sector (rings and end-face arcs), in mm."""
    g = sector.graph
    return [tuple(x * 1000. for x in g.value(n, "centre")) + (g.value(n, "radius") * 1000.,)
            for n in g.nodes.values() if n.kind == 31]


def rewrite(data, angle, *, accept=None, prefer=None, hints=None, codecs=None, older=None):
    """The source part with its full-turn Revolve at `angle` radians. Returns (bytes, details).

    accept(sector) -> bool picks the partial turn (FreeCAD's rebuilt shape); prefer names a candidate."""
    from .sw2fc import xt
    from .part_save_version import format_from_streams
    if codecs is None:
        from .native_body_position import codecs as load
        codecs = load()
    archive_codec, graph_codec = codecs
    archive = archive_codec["parse_archive"](data)
    streams = {name: member.expanded for name, member in archive.streams.items()}
    require(sum(name.endswith("-ResolvedFeatures") for name in streams) == 1 and PARTITION in streams,
            "Expected one configuration")
    version = format_from_streams(streams)
    if older is None:
        older = older_layouts()
    feature, name, q, old, origin, direction = read_turn(streams[HISTORY], version, older)
    require(isfinite(angle) and pi / 180. - 1e-12 <= angle <= tau - pi / 180. + 1e-12,
            "Choose an angle between 1 and 359 degrees")
    require(accept is not None or prefer is not None, "FreeCAD's rebuilt shape is needed to choose the turn")
    active, tail = ps.split_partition(streams[PARTITION])
    if tail:
        _, rest = ps.split_partition(tail)
        require(not rest, "Unexpected extra solid frames")
    results = candidates(active, streams[HISTORY], angle, graph_codec, xt, hints, older)
    if prefer is not None:      # tests: a named candidate
        results = [r for r in results if r[0] == prefer]
    elif accept is not None:
        results = [r for r in results if accept(r[2])]
    require(results, "No partial turn matches the shape FreeCAD rebuilt")
    if accept is not None:      # candidates that agree with FreeCAD must be the same solid
        same = lambda a, b: ps.same_points(sorted(a), sorted(b))
        require(all(same(vertices_mm(r[2]), vertices_mm(results[0][2])) and
                    same(circles_mm(r[2]), circles_mm(results[0][2])) for r in results[1:]),
                "More than one partial turn fits the shape FreeCAD rebuilt")
    label, raw, sector, sign = results[0]
    old_box = ps.model_box(streams)
    replacements = ps.write_bounds(streams, old_box, sector_box(sector))
    replacements[PARTITION] = ps.frame(raw)
    replacements[HISTORY] = write_history(streams[HISTORY], q, angle, sign, direction)
    if KEYWORDS in streams:
        replacements[KEYWORDS] = write_keywords(streams[KEYWORDS], feature, name, angle)
    result = archive_codec["rewrite_archive"](archive, replacements, relocate=True)
    if DISPLAY in archive.streams:
        from .native_archive_cache import omit_display
        result = omit_display(archive_codec, archive_codec["parse_archive"](result))
    details = {"feature": name, "old": degrees(old), "new": degrees(angle), "candidate": label,
               "faces": sum(n.kind == 14 for n in sector.graph.nodes.values()), "version": version}
    return result, details
