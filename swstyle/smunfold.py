# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Unfold and Fold (Sheet Metal tab).

Unfold flattens the bends you pick so you can cut across them; Fold folds them back with the cuts.
- Unfold PropertyManager: Selections with the Fixed face, Bends to unfold and Collect All Bends.
- Fold PropertyManager: Selections with the Fixed face, Bends to fold and Collect All Bends.

The geometry is FreeWorks' own (the SheetMetal add-on unfolds the whole part only):
- Unfold splits the solid at the two ends of each bend, lays the bend flat as a strip as long as
  the bend's neutral fibre (angle x (inner radius + K-Factor x thickness)) and moves the far side
  of the part with it. The side holding the fixed face stays where it is.
- Fold compares the part with the Unfold's flat shape. What was cut away (or added) is taken back
  through each bend: on the flat sides it moves with them, on the strip it is wrapped round the bend.
  The folded part before the Unfold, minus those cuts, is the result, so its faces stay exact.

Bends are named as SolidWorks names them, by the feature that made them: EdgeBend1, SketchBend1...
"""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

import copy
import math
import os

import FreeCAD as App
import FreeCADGui as Gui
import Part
from PySide import QtCore, QtWidgets

from . import naming, smflatten
from . import pmboxes
from .smbaseflange import _box
from .smedgeflange import error_label
from .facemerge import tidy

UNFOLD = "SWStyle_SMUnfold"
FOLD = "SWStyle_SMFold"
GROUP = "Unfold"
V = App.Vector
TOL = 1e-5
# the feature that made a bend -> SolidWorks' name for its bends
BEND_NAMES = {"SMBaseBend": "BaseBend", "SMBendWall": "EdgeBend", "SMFoldWall": "SketchBend", "SWJog": "JogBend",
              "SMHem": "HemBend", "SWMiterFlange": "MiterBend",
              "SWConvertSolid": "SharpBend", "SWInsertBends": "SharpBend"}


# ================================================================ geometry
def _cylinders(shape):
    return [f for f in shape.Faces if f.Surface.TypeId == "Part::GeomCylinder"]


def _one_line(axis, centre, axis2, centre2):
    if abs(abs(axis.dot(axis2)) - 1) > 1e-7:
        return False
    d = centre2 - centre
    return (d - axis * d.dot(axis)).Length < 1e-5


def _coaxial(f, g):
    a, b = f.Surface, g.Surface
    return _one_line(a.Axis, a.Center, b.Axis, b.Center)


def _radial(surface, p):
    q = p - surface.Center
    return q - surface.Axis * q.dot(surface.Axis)


def _ends(face):
    """The radial directions of a cylindrical face's two straight ends."""
    s = face.Surface
    u0, u1, _v0, _v1 = face.ParameterRange
    return [_radial(s, s.value(u, 0)).normalize() for u in (u0, u1)]


def _same_ends(f, g):
    a, b = _ends(f), _ends(g)
    return ((a[0] - b[0]).Length < 1e-5 and (a[1] - b[1]).Length < 1e-5) or \
        ((a[0] - b[1]).Length < 1e-5 and (a[1] - b[0]).Length < 1e-5)


def bends_of(shape):
    """Every bend of a sheet metal shape: [(inner faces, outer faces)]. A bend is the coaxial cylinders
    of two radii over the same angle; a cut through it leaves several faces, still one bend."""
    groups, axes = [], []             # axes: axis and centre of each group's first face (Surface is slow to ask)
    for f in _cylinders(shape):
        surface = f.Surface
        axis, centre = surface.Axis, surface.Center
        for g, (a, c) in zip(groups, axes):
            if _one_line(a, c, axis, centre) and _same_ends(g[0], f):
                g.append(f)
                break
        else:
            groups.append([f])
            axes.append((axis, centre))
    out = []
    lines = [e for e in shape.Edges if not e.Degenerated and e.Curve.TypeId == "Part::GeomLine"]
    for g in groups:
        radii = sorted({round(f.Surface.Radius, 6) for f in g})
        if len(radii) >= 2:
            inner = [f for f in g if abs(f.Surface.Radius - radii[0]) < 1e-6]
            outer = [f for f in g if abs(f.Surface.Radius - radii[1]) < 1e-6]
            out.append((inner, outer))
        elif any(all(_radial(g[0].Surface, v.Point).Length < 1e-6 for v in e.Vertexes) for e in lines):
            out.append(([], g))     # a closed hem: no inside radius, the inside is the sharp edge on the axis
    return out
    return out


def probe(inner, outer):
    """A point in the middle of the bend's material (kept on the feature to find the bend again)."""
    f = outer[0]
    u0, u1, v0, v1 = f.ParameterRange
    p = f.valueAt((u0 + u1) / 2, (v0 + v1) / 2)
    ri = inner[0].Surface.Radius if inner else 0.0
    return p - _radial(f.Surface, p).normalize() * ((f.Surface.Radius - ri) / 2)


def find_bend(shape, point):
    """The bend whose material holds point, or a hole cut through it: (inner faces, outer faces)."""
    for inner, outer in bends_of(shape):
        s = outer[0].Surface
        rho = _radial(s, point).Length
        if not ((inner[0].Surface.Radius if inner else 0.0) - TOL <= rho <= s.Radius + TOL):
            continue
        u, _v = s.parameter(point)
        u0, u1, _v0, _v1 = outer[0].ParameterRange
        while u < u0 - 1e-7:
            u += 2 * math.pi
        if u > u1 + 1e-7:
            continue
        ts = [(v.Point - s.Center).dot(s.Axis) for f in inner + outer for v in f.Vertexes]
        t = (point - s.Center).dot(s.Axis)
        if min(ts) - TOL <= t <= max(ts) + TOL:
            return inner, outer
    return None


def bend_of_face(shape, face):
    """The bend a picked face belongs to."""
    if face.Surface.TypeId != "Part::GeomCylinder":
        return None
    for inner, outer in bends_of(shape):
        if any(face.isSame(f) for f in inner + outer):
            return inner, outer
    return None


class Bend:
    """One bend and its frame: axis line (C, a), radii, angle; after orient(): the frame at the fixed end."""

    def __init__(self, inner, outer, kfactor):
        s = outer[0].Surface
        self.C, self.a = V(s.Center), V(s.Axis)
        self.surface = s
        self.Ri, self.Ro = (inner[0].Surface.Radius if inner else 0.0), s.Radius
        self.T = self.Ro - self.Ri
        self.K = kfactor
        self.Rn = self.Ri + kfactor * self.T
        self.u0, self.u1, _v0, _v1 = outer[0].ParameterRange
        self.theta = self.u1 - self.u0
        ts = [(v.Point - self.C).dot(self.a) for f in inner + outer for v in f.Vertexes]
        self.t0, self.t1 = min(ts), max(ts)
        self.inner, self.outer = inner, outer
        self.ref = outer[0]
        # u turns about the axis or against it (an indirect cylinder): sweep turns e(u0) towards e(u1)
        e0, e1 = self.radial(self.u0), self.radial(self.u0 + min(self.theta, 0.1))
        self.sweep = self.a if e0.cross(e1).dot(self.a) > 0 else self.a * -1

    def radial(self, u):
        p = _radial(self.surface, self.surface.value(u, 0))
        p.normalize()
        return p

    def seam_face(self, u, d=0.01, past=None):
        e, past = self.radial(u), d if past is None else past
        pts = [self.C + self.a * t + e * r for t, r in ((self.t0 - past, self.Ri - d), (self.t1 + past, self.Ri - d),
                                                        (self.t1 + past, self.Ro + d), (self.t0 - past, self.Ro + d))]
        return Part.Face(Part.makePolygon(pts + pts[:1]))

    def seam_end(self, u, shape):
        """The part's section at one end of the bend, without that of a bend beside it: a closed bend end is longer at
        the other end, and there the whole seam_face would also cut its neighbour. A slanting end can be longest inside
        the sheet; at a square one the section stops where the bend does, as its neighbour's can be joined to it."""
        e, lines, spans = self.radial(u), [], {}
        for edge in (x for f in self.inner + self.outer for x in f.Edges):
            ends = [v.Point - self.C for v in edge.Vertexes]
            if len(ends) == 2 and all((q - self.a * q.dot(self.a)).normalize().dot(e) > 1 - 1e-10 for q in ends):
                lines.append(Part.Vertex(edge.CenterOfMass))
                spans.setdefault(round(ends[0].dot(e), 6), []).extend(q.dot(self.a) for q in ends)
        past = self.Ro + self.T
        t0, t1 = self.t0 - past, self.t1 + past
        if len(spans) == 2:
            a, b = spans.values()
            t0 = min(a) if abs(min(a) - min(b)) < 1e-6 else t0
            t1 = max(a) if abs(max(a) - max(b)) < 1e-6 else t1
        pts = [self.C + self.a * t + e * r for t, r in ((t0, self.Ri - 0.01), (t1, self.Ri - 0.01), (t1, self.Ro + 0.01), (t0, self.Ro + 0.01))]
        seam = Part.Face(Part.makePolygon(pts + pts[:1]))
        faces = [f for f in shape.common(seam).Faces if any(f.distToShape(v)[0] < 1e-5 for v in lines)]
        if not faces:
            raise ValueError("This bend cannot be unfolded from the fixed face")
        return Part.makeCompound(faces)

    def in_sector(self, p):
        """p lies in the bend's sector (between its two ends, between its radii)."""
        rho = _radial(self.surface, p).Length
        if not (self.Ri - TOL <= rho <= self.Ro + TOL):
            return False
        u, _v = self.surface.parameter(p)
        while u < self.u0 - 1e-7:
            u += 2 * math.pi
        return u <= self.u1 + 1e-7

    def orient(self, fixed_at_u0):
        """ax turns the fixed end onto the moving end; e0 points from the axis to the fixed end;
        d0 runs from the fixed end into the bend (and along the flat strip)."""
        self.ax = V(self.sweep) if fixed_at_u0 else self.sweep * -1
        self.e0 = self.radial(self.u0 if fixed_at_u0 else self.u1)
        self.d0 = self.ax.cross(self.e0)
        self.L = self.theta * self.Rn

    def moving(self):
        """Placement taking the far side from folded to flat."""
        rot = App.Placement(V(), App.Rotation(self.ax, -math.degrees(self.theta)), self.C)
        return App.Placement(self.d0 * self.L, App.Rotation()).multiply(rot)

    def to_flat(self, p):
        q = p - self.C
        t = q.dot(self.ax)
        rad = q - self.ax * t
        phi = math.atan2(rad.dot(self.d0), rad.dot(self.e0))
        if phi < -1e-6:
            phi += 2 * math.pi
        phi = min(max(phi, 0.0), self.theta)
        return self.C + self.e0 * self.Ri + self.d0 * (phi * self.Rn) + self.ax * t

    def to_folded(self, p, r=None):
        """A point of the flat strip -> the bend (at its own depth, or at radius r)."""
        q = p - self.C
        s, t = q.dot(self.d0), q.dot(self.ax)
        depth = q.dot(self.e0) if r is None else r
        return self.C + App.Rotation(self.ax, math.degrees(s / self.Rn)).multVec(self.e0 * depth) + self.ax * t


def _straight(pts):
    a, b = pts[0], pts[-1]
    d = b - a
    if d.Length < 1e-9:
        return False
    d.normalize()
    return all(((p - a) - d * (p - a).dot(d)).Length < 1e-5 for p in pts)


def _map_wire(wire, fn, n=24):
    edges = []
    for e in wire.OrderedEdges:
        pts = [fn(p) for p in e.discretize(n)]
        if _straight(pts):
            edges.append(Part.makeLine(pts[0], pts[-1]))
        else:
            c = Part.BSplineCurve()
            c.interpolate(pts)
            edges.append(c.toShape())
    return Part.Wire(Part.__sortEdges__(edges))


def _strip(bend, pieces, neutral=False):
    """The bend's material laid flat: its outer faces unrolled, thickened by the sheet thickness. neutral: its section
    at the neutral radius instead, where slanting ends are neither too long nor too short."""
    faces = []
    if neutral:
        middle = (bend.radial(bend.u0) + bend.radial(bend.u1)).normalize() if bend.theta < math.pi - 1e-3 \
            else bend.radial((bend.u0 + bend.u1) / 2)
        tube = Part.makeCylinder(bend.Rn, bend.t1 - bend.t0 + 2)
        tube.Placement = App.Placement(bend.C + bend.a * (bend.t0 - 1), App.Rotation(middle * -1, V(), bend.a, "ZXY"))
        round_ = next(f for f in tube.Faces if f.Surface.TypeId == "Part::GeomCylinder")
        for f in round_.common(pieces[0].fuse(pieces[1:]) if len(pieces) > 1 else pieces[0]).Faces:
            faces.append(Part.makeFace([_map_wire(w, bend.to_flat) for w in f.Wires], "Part::FaceMakerBullseye"))
    for piece in pieces if not neutral else ():
        for f in piece.Faces:
            if f.Surface.TypeId == "Part::GeomCylinder" and abs(f.Surface.Radius - bend.Ro) < 1e-6 \
                    and _coaxial(f, bend.ref):
                faces.append(Part.makeFace([_map_wire(w, bend.to_flat) for w in f.Wires], "Part::FaceMakerBullseye"))
    solids = [f.extrude(bend.e0 * bend.T) for f in faces]
    return solids[0].fuse(solids[1:]).removeSplitter() if len(solids) > 1 else solids[0]


def wrap(bend, face):
    """A face of the flat strip, wrapped round the bend through the whole thickness."""
    ri = max(bend.Ri, 1e-4)        # a closed hem has no inside radius
    cyl = Part.Cylinder()
    cyl.Center, cyl.Axis, cyl.Radius = bend.C, bend.ax, ri
    wires = [_map_wire(w, lambda p: bend.to_folded(p, ri)) for w in face.Wires]
    f = Part.Face(cyl, wires[0])
    f.validate()
    for w in wires[1:]:
        f = f.cut(Part.Face(cyl, w)).Faces[0]
    inside = bend.to_folded(face.CenterOfMass, bend.Ri + bend.T / 2)
    try:
        solid = f.makeOffsetShape(bend.Ro - ri, 1e-7, fill=True)
        if not solid.isInside(inside, TOL, True):
            solid = f.makeOffsetShape(ri - bend.Ro, 1e-7, fill=True)
        if solid.isValid() and solid.Volume > 0:
            return solid
    except Exception as e:
        _fw_log("smunfold.py:wrap", e)
        solid = None
    made = _wrap_sides(bend, face, ri)
    if made is None and solid is None:
        raise ValueError("A bend's cut could not be folded back")
    return made or solid


def _wrap_sides(bend, face, ri):
    """wrap made of its sides, for a face the offset fails on; None when they do not close."""
    if len(face.Wires) != 1:
        return None
    try:
        rings = [_map_wire(face.OuterWire, lambda p, r=r: bend.to_folded(p, r)) for r in (ri, bend.Ro)]
        faces = []
        for ring, r in zip(rings, (ri, bend.Ro)):
            cyl = Part.Cylinder()
            cyl.Center, cyl.Axis, cyl.Radius = bend.C, bend.ax, r
            f = Part.Face(cyl, ring)
            f.validate()
            faces.append(f)
        for a, b in zip(rings[0].OrderedEdges, rings[1].OrderedEdges):
            faces.append(Part.makeRuledSurface(a, b))
        shell = Part.makeCompound(faces)
        shell.sewShape(1e-5)
        solid = Part.Solid(shell.Shells[0])
        solid = solid if solid.Volume > 0 else solid.reversed()
        return solid if solid.isValid() and solid.Volume > 0 else None
    except Exception as e:
        _fw_log("smunfold.py:_wrap_sides", e)
        return None


def _holding(pieces, point):
    return next((i for i, s in enumerate(pieces) if s.isInside(point, TOL, True)), None)


def _contact(solid, seam):
    """solid sits on the seam face (shares material across it), not just touching it at an edge."""
    n, p = seam.Faces[0].normalAt(0, 0), seam.Faces[0].CenterOfMass
    area = 0.0
    for f in solid.Faces:
        if f.Surface.TypeId == "Part::GeomPlane" and abs(abs(f.normalAt(0, 0).dot(n)) - 1) < 1e-7 \
                and abs((f.CenterOfMass - p).dot(n)) < TOL:
            # the tip of a rolled hem touches the sheet it comes back to, and the seam reaches 0.01 into that sheet:
            # a strip no wider than that is no joint
            area += sum(c.Area for c in f.common(seam).Faces if 2 * c.Area > 0.011 * c.Length)
    return area > 1e-6


def _with_wall(bend, piece):
    """piece holds more than the bend: the cut at the bend's end missed a corner, and a wall is still joined to it."""
    return any(_radial(bend.surface, v.Point).Length > bend.Ro + 1e-3 for v in piece.Vertexes)


def unfold_bend(shape, bend, fixed_point):
    """Lay one bend flat. Returns the new shape and the step (bend, zones) that Fold reverses."""
    res, _map = shape.generalFuse([bend.seam_face(bend.u0), bend.seam_face(bend.u1)])
    pieces = res.Solids
    ia = _holding(pieces, fixed_point)
    if ia is None:
        raise ValueError("The fixed face is not on the part")
    A = pieces[ia]

    def in_bend(piece):
        return any(f.Surface.TypeId == "Part::GeomCylinder" and _coaxial(f, bend.ref)
                   and min(abs(f.Surface.Radius - bend.Ro), abs(f.Surface.Radius - bend.Ri)) < 1e-6 for f in piece.Faces)
    inbend = [s for i, s in enumerate(pieces) if i != ia and in_bend(s)]
    rest = [s for i, s in enumerate(pieces) if i != ia and not in_bend(s)]
    seams = [_contact(A, bend.seam_face(u)) for u in (bend.u0, bend.u1)]
    if not inbend or all(seams):
        # the fixed side holds both ends: the part closes round this bend
        raise ValueError("This bend cannot be unfolded from the fixed face")
    bend.orient(seams[0])
    strip = _strip(bend, inbend)
    M = bend.moving()
    moved = []
    for s in rest:
        c = s.copy()
        c.transformShape(M.toMatrix())
        moved.append(c)
    out = tidy(A.fuse([strip] + moved))
    if len(out.Solids) == 1:
        out = out.Solids[0]
    lost = any(_with_wall(bend, s) for s in inbend)
    clash = lost or sum(x.Volume for x in [A, strip] + moved) - out.Volume > 1e-3
    return out, {"bend": bend, "A": A, "strip": strip, "B": moved, "far": rest, "M": M, "clash": clash, "lost": lost}


def unfold(shape, probes, fixed_point, kfactor):
    """Unfold the bends at probes (points in their material) keeping fixed_point's side still.
    kfactor is one K-Factor, or a list with one for each bend."""
    probes = list(probes)
    ks = list(kfactor) if isinstance(kfactor, (list, tuple)) else [kfactor] * len(probes)
    failed = None
    try:
        flat, steps = _unfold_in_turn(shape, probes, fixed_point, ks)
        if not any(s["clash"] for s in steps):
            return flat, steps
        if any(s["lost"] for s in steps):       # a wall is not in the flat
            failed = ValueError("This bend cannot be unfolded from the fixed face")
    except Exception as e:
        failed = e
    # one bend laid flat ran into another that was still folded, as the closed bend ends of a Closed Corner do
    try:
        apart = _unfold_apart(shape, probes, fixed_point, ks)
    except Exception as e:
        _fw_log("smunfold.py:unfold", e)
        apart = None
    if apart is not None:
        return apart
    if failed is not None:
        raise failed
    return flat, steps


def _unfold_in_turn(shape, probes, fixed_point, ks):
    steps, probes = [], list(probes)
    for i in range(len(probes)):
        found = find_bend(shape, probes[i])
        if found is None:
            raise ValueError("A bend to unfold is no longer there")
        bend = Bend(found[0], found[1], ks[i])
        shape, step = unfold_bend(shape, bend, fixed_point)
        for j in range(i + 1, len(probes)):
            if any(s.isInside(probes[j], TOL, True) for s in step["far"]):
                probes[j] = step["M"].multVec(probes[j])
        steps.append(step)
    return shape, steps


class _Apart(list):
    """The steps of bends laid flat all at once: each step holds its bend and strip as they lie in the flat shape. zones is what
    the flat is made of: [(solid in the flat, its bend or None, Placement from the folded part to the flat)]. parts are
    the same pieces folded: [([solids], its bend or None, Placement)]."""
    zones = parts = ()

    def point_flat(self, p):
        """A point of the folded part -> the flat shape."""
        sides = [(solid, placement) for solid, bend, placement in self.zones if bend is None]
        for solid, placement in sides:
            if solid.isInside(placement.multVec(p), 1e-4, True):
                return placement.multVec(p)
        for _solid, bend, placement in self.zones:
            if bend is not None and bend.in_sector(p) and bend.t0 - TOL <= (p - bend.C).dot(bend.a) <= bend.t1 + TOL:
                return placement.multVec(bend.to_flat(p))
        _solid, placement = min(sides, key=lambda x: x[0].distToShape(Part.Vertex(x[1].multVec(p)))[0])
        return placement.multVec(p)


def _unfold_apart(shape, probes, fixed_point, ks, lap=False):
    """Lay the bends flat all at once: the part is taken apart at every bend first and joined again when all of it is
    flat. Returns None when parts of the flat lie on each other, unless lap allows it."""
    bends = []
    for p, k in zip(probes, ks):
        found = find_bend(shape, p)
        if found is None:
            raise ValueError("A bend to unfold is no longer there")
        bends.append(Bend(found[0], found[1], k))
    seams = [(b.seam_end(b.u0, shape), b.seam_end(b.u1, shape)) for b in bends]
    pieces = shape.generalFuse([f for pair in seams for s in pair for f in s.Faces])[0].Solids

    def of_bend(piece):
        """The bend whose material piece is."""
        for i, b in enumerate(bends):
            for f in piece.Faces:
                if (f.Surface.TypeId == "Part::GeomCylinder" and _coaxial(f, b.ref)
                        and min(abs(f.Surface.Radius - b.Ro), abs(f.Surface.Radius - b.Ri)) < 1e-6
                        and b.t0 - TOL <= (f.CenterOfMass - b.C).dot(b.a) <= b.t1 + TOL):
                    return i
        return None

    owner = [of_bend(p) for p in pieces]
    for p, i in zip(pieces, owner):
        if i is not None and _with_wall(bends[i], p):
            raise ValueError("This bend cannot be unfolded from the fixed face")
    flat, steps, over = _laid_apart(bends, seams, pieces, owner, fixed_point, False)
    if over > 1e-3 and not lap:
        flat, steps, over = _laid_apart(bends, seams, pieces, owner, fixed_point, True)
    # the tips of two walls that meet at a corner may touch by a hair
    return (flat, steps) if lap or over < 1e-4 * min(p.Volume for p, i in zip(pieces, owner) if i is None) else None


def _laid_apart(bends, seams, pieces, owner, fixed_point, neutral):
    """The pieces of _unfold_apart laid flat: (flat, steps, how much of it lies on each other)."""
    rigid = [p for p, i in zip(pieces, owner) if i is None]
    root = _holding(rigid, fixed_point)
    if root is None:
        raise ValueError("The fixed face is not on the part")
    placed, todo, zones, parts, laid, strips = {root: App.Placement()}, [root], [], [], [None] * len(bends), [None] * len(bends)
    while todo:
        at = todo.pop(0)
        for i, b in enumerate(bends):
            touch = [_contact(rigid[at], s) for s in seams[i]] if laid[i] is None else (False, False)
            if not any(touch):
                continue
            if all(touch):
                raise ValueError("This bend cannot be unfolded from the fixed face")
            b.orient(touch[0])
            here = placed[at]
            metal = [p for p, j in zip(pieces, owner) if j == i]
            strip = _strip(b, metal, neutral)
            strip.transformShape(here.toMatrix())
            zones.append((strip, b, here))
            parts.append((metal, b, here))
            laid[i], strips[i] = _moved_bend(b, here), strip
            there = here.multiply(b.moving())
            for j, piece in enumerate(rigid):
                if _contact(piece, seams[i][1 if touch[0] else 0]):
                    if j in placed:
                        raise ValueError("This bend cannot be unfolded from the fixed face")
                    placed[j] = there
                    todo.append(j)
    if None in laid or len(placed) < len(rigid):
        raise ValueError("This bend cannot be unfolded from the fixed face")
    for j, piece in enumerate(rigid):
        parts.append(([piece], None, placed[j]))
        piece = piece.copy()
        piece.transformShape(placed[j].toMatrix())
        zones.append((piece, None, placed[j]))
    solids = [z[0] for z in zones]
    out = tidy(solids[0].fuse(solids[1:]))
    steps = _Apart({"bend": b, "strip": s} for b, s in zip(laid, strips))
    steps.zones, steps.parts = zones, parts
    over = sum(s.Volume for s in solids) - out.Volume
    return (out.Solids[0] if len(out.Solids) == 1 else out), steps, over


def _moved_bend(bend, placement):
    out = copy.copy(bend)
    out.C = placement.multVec(bend.C)
    for name in ("a", "sweep", "ax", "e0", "d0"):
        setattr(out, name, placement.Rotation.multVec(getattr(bend, name)))
    return out


def _solids(shape):
    return [s for s in shape.Solids if s.Volume > 1e-9]


def _shared(a, b):
    """The solids of what a and b have in common. Each is cleaned first: where a hole runs over the end of a bend, the
    pieces OpenCASCADE cuts there can be inside out in part, and that part of a cut was not folded back."""
    clean = a.removeSplitter(), b.removeSplitter()
    most = min(abs(x.Volume) for x in clean) * (1 + 1e-6) + 1e-9
    for x, y in (clean, clean[::-1], (a, b), (b, a)):
        out = x.common(y)
        if all(s.isValid() and s.Volume > 0 for s in out.Solids) and out.Volume <= most:
            break
    return _solids(out)


def _wrapped(bend, solid):
    """The solids that a solid on the bend's flat strip becomes round the bend."""
    level = (bend.C + bend.e0 * (bend.Ri + bend.T / 2)).dot(bend.e0)
    wires = solid.slice(bend.e0, level)
    if not wires:
        return []
    face = Part.makeFace(wires, "Part::FaceMakerBullseye")
    face.translate(bend.e0 * -(bend.T / 2))
    return [s for f in face.Faces for s in _solids(wrap(bend, f))]


def cut_flat(shape, probes, fixed_point, kfactor, make_tool):
    """shape cut by a body made for its flat: the bends at probes are laid flat, make_tool(steps) gives the body, and
    the cut is folded back."""
    out = failed = None
    try:
        flat, steps = _unfold_in_turn(shape, probes, fixed_point, [kfactor] * len(probes))
        if not any(s["clash"] for s in steps):
            out = fold(shape, flat, flat.cut(make_tool(steps)), steps)
            if out.isValid() and len(out.Solids) == len(shape.Solids):
                return out
    except Exception as e:
        failed = e
    # with closed bend ends each bend and wall is cut by itself, so bends whose flats lie on each other are both cut,
    # and slanting bend ends through and through
    try:
        _flat, steps = _unfold_apart(shape, probes, fixed_point, [kfactor] * len(probes), True)
        left, cutter, thickness = [], make_tool(steps), steps[0]["bend"].T
        for metal, bend, placement in steps.parts:
            body = cutter.copy()
            body.transformShape(placement.inverse().toMatrix())
            if bend is not None:
                body = _wrapped_past(bend, body)
            for piece in metal:
                left += piece.cut(body).Solids if body and piece.distToShape(
                    body if hasattr(body, "distToShape") else Part.makeCompound(body))[0] < TOL else [piece]
        walls = [piece for metal, bend, _placement in steps.parts if bend is None for piece in metal]
        apart = _no_crumbs(_without_tips(tidy(left[0].fuse(left[1:])), walls), thickness, 0.5)
        if out is None or not out.Solids or apart.isValid() and 0 < len(apart.Solids) <= len(out.Solids):
            out = apart
    except Exception as e:
        _fw_log("smunfold.py:cut_flat", e)
        if out is None:
            raise failed or e
    return out


def _without_tips(out, walls):
    """out without the pieces that hold nothing of a wall: the tips a tear cuts loose from the bends are waste."""
    solids = out.Solids
    kept = [s for s in solids if any(s.common(w).Volume > 1e-6 for w in walls)] if len(solids) > 1 else solids
    if not kept or len(kept) == len(solids):
        return out
    return kept[0] if len(kept) == 1 else Part.makeCompound(kept)


def _wrapped_past(bend, solid, d=0.01):
    """The solids a body on the flat becomes round the bend, a little thicker than the sheet and as long as the body."""
    a, b = (min(bend.t0, bend.t1) - bend.Ro - bend.T, max(bend.t0, bend.t1) + bend.Ro + bend.T)
    corner = bend.C + bend.a * a + bend.e0 * bend.Ri
    slab = Part.Face(Part.makePolygon([corner, corner + bend.a * (b - a), corner + bend.a * (b - a) + bend.d0 * bend.L,
                                       corner + bend.d0 * bend.L, corner])).extrude(bend.e0 * bend.T)
    fat = copy.copy(bend)
    fat.Ri, fat.Ro = max(bend.Ri - d, 0.0), bend.Ro + d
    return [w for s in _solids(slab.common(solid)) for w in _wrapped(fat, s)]


def fold_back(steps, pieces):
    """Material in the flat shape -> folded, through the steps in reverse."""
    if isinstance(steps, _Apart):
        out = []
        for r in pieces:
            for flat, bend, placement in steps.zones:
                for c in _shared(r, flat):
                    c.transformShape(placement.inverse().toMatrix())
                    out.extend(_wrapped(bend, c) if bend is not None else [c])
        return out
    for step in reversed(steps):
        bend, inv = step["bend"], step["M"].inverse().toMatrix()
        out = []
        for r in pieces:
            out.extend(_shared(r, step["A"]))
            for b in step["B"]:
                for c in _shared(r, b):
                    c.transformShape(inv)
                    out.append(c)
            for s in _shared(r, step["strip"]):
                out.extend(_wrapped(bend, s))
        pieces = out
    return pieces


def fold_back_added(steps, pieces):
    """Material added on the flat shape moves with the side it stands on (on a strip it is left out)."""
    if isinstance(steps, _Apart):
        out = []
        for r in pieces:
            _flat, bend, placement = min(steps.zones, key=lambda z: r.distToShape(z[0])[0])
            if bend is None:
                r = r.copy()
                r.transformShape(placement.inverse().toMatrix())
                out.append(r)
        return out
    for step in reversed(steps):
        inv = step["M"].inverse().toMatrix()
        out = []
        for r in pieces:
            zones = [("A", step["A"]), ("strip", step["strip"])] + [("B", b) for b in step["B"]]
            kind, _z = min(zones, key=lambda z: r.distToShape(z[1])[0])
            if kind == "B":
                r = r.copy()
                r.transformShape(inv)
            if kind != "strip":
                out.append(r)
        pieces = out
    return pieces


def fold(folded, flat, current, steps):
    """The folded part with what changed between the flat shape and current taken back through the bends."""
    removed = _solids(flat.cut(current))
    added = _solids(current.cut(flat))
    out = folded
    if removed:
        out = out.cut(fold_back(steps, removed), 1e-5)
    if added:
        back = fold_back_added(steps, added)
        if back:
            out = out.fuse(back, 1e-5)
    return _no_crumbs(tidy(out), steps[0]["bend"].T if steps else 0.0)


def _no_crumbs(out, thickness, size=0.05):
    """out without crumbs: a cut that meets a hole in the bend leaves one where their two unrolled edges differ by a
    hair."""
    solids = out.Solids
    if len(solids) > 1 and thickness:
        biggest, crumb = max(s.Volume for s in solids), size * thickness ** 3
        kept = [s for s in solids if s.Volume == biggest or s.Volume > crumb]
        if len(kept) < len(solids):
            solids = kept
            out = kept[0] if len(kept) == 1 else Part.makeCompound(kept)
    return solids[0] if len(solids) == 1 else out


def point_back(steps, p):
    """A point of the flat shape -> folded."""
    if isinstance(steps, _Apart):
        _flat, bend, placement = min(steps.zones, key=lambda z: z[0].distToShape(Part.Vertex(p))[0])
        p = placement.inverse().multVec(p)
        return bend.to_folded(p) if bend is not None else p
    for step in reversed(steps):
        bend = step["bend"]
        if step["A"].isInside(p, TOL, True):
            continue
        if step["strip"].isInside(p, TOL, True):
            p = bend.to_folded(p)
            continue
        p = step["M"].inverse().multVec(p)
    return p


def inside_point(face):
    """A point on face (its centre when that lies on it)."""
    p = face.CenterOfMass
    if face.isInside(p, 1e-6, True):
        return p
    mesh = face.tessellate(0.1)
    a, b, c = (mesh[0][i] for i in mesh[1][0])
    return (a + b + c) * (1.0 / 3)


# ================================================================ naming
def _maker(body, before, point):
    """The feature that made the bend at point (the first one in the body's history that has it)."""
    for o in body.Group:
        if o is before:
            break
        if not o.isDerivedFrom("PartDesign::Feature") or o.Shape.isNull():
            continue
        try:
            if find_bend(o.Shape, point) is not None:
                return o
        except Exception:
            continue
    return None


def _axis_key(inner, outer):
    """Where a bend's axis lies (its point nearest the origin), unchanged by cuts through the bend."""
    s = outer[0].Surface
    c = s.Center - s.Axis * s.Center.dot(s.Axis)
    return tuple(round(x, 3) + 0.0 for x in (c.x, c.y, c.z))


def bend_names(body, feature, shape):
    """[(name, probe)] for every bend of shape (the shape before feature): EdgeBend1, SketchBend1..."""
    found = []
    for inner, outer in bends_of(shape):
        p = probe(inner, outer)
        maker = _maker(body, feature, p) if body is not None else None
        kind = BEND_NAMES.get(type(getattr(maker, "Proxy", None)).__name__, "Bend")
        order = body.Group.index(maker) if maker is not None and maker in body.Group else 10 ** 6
        found.append((order, _axis_key(inner, outer), kind, p))
    found.sort(key=lambda x: (x[0], x[1]))
    counts, out = {}, []
    for _o, _k, kind, p in found:
        counts[kind] = counts.get(kind, 0) + 1
        out.append(("%s%d" % (kind, counts[kind]), p))
    return out


# ================================================================ features
def _body_of(obj):
    return next((p for p in obj.InList if p.TypeId == "PartDesign::Body"), None)


def _kfactor(body, shape=None):
    root = smflatten.root(body) if body is not None else None
    from . import smbendtable
    try:
        return smbendtable.k_of(root, shape or body.Shape) if root is not None else 0.5
    except ValueError:
        return float(getattr(root, "SWKFactor", 0.5))


def _factors(obj, shape):
    """The K-Factor of each bend the Unfold obj lays flat, as in the Flat-Pattern: the part's as it is now, or the
    one of the flange's own Custom Bend Allowance. The strip was as long as if every bend had the K-Factor the part
    had when the Unfold was made."""
    body = _body_of(obj)
    k = _kfactor(body, shape)
    if abs(k - obj.KFactor) > 1e-12:
        obj.KFactor = k
    own, found = smflatten._custom_k(body, k, shape), [find_bend(shape, p) for p in obj.BendPoints]
    return [own.bend(f) if f is not None else k for f in found]


_LAST = None        # the open Unfold/Fold PropertyManager
_STEPS = {}         # (document, Unfold name) -> the steps of its last unfold, for Fold


def _follow(obj):
    """The fixed face and an Unfold's bends follow an edit before the feature."""
    from . import pointrefs
    pointrefs.follow(obj, obj.BaseFeature, "FixedPoint", "face")
    if "BendPoints" in obj.PropertiesList:
        pointrefs.follow(obj, obj.BaseFeature, "BendPoints", "bend")


class SWUnfold:
    def __init__(self, obj):
        add = obj.addProperty
        add("App::PropertyString", "FixedFace", GROUP, "Fixed face as picked")
        add("App::PropertyVector", "FixedPoint", GROUP, "A point on the fixed face")
        add("App::PropertyStringList", "Bends", GROUP, "Bends to unfold")
        add("App::PropertyVectorList", "BendPoints", GROUP, "A point in each bend's material")
        add("App::PropertyFloat", "KFactor", GROUP, "K-Factor")
        obj.KFactor = 0.5
        obj.Proxy = self

    def execute(self, obj):
        base = obj.BaseFeature
        if base is None:
            raise ValueError("Unfold: needs a sheet metal part")
        from . import simplefeature        # take: a part begun on the Front Plane has a Placement, the step gets it too
        _follow(obj)
        shape = base.Shape.copy()
        if not obj.BendPoints:
            _STEPS[(obj.Document.Name, obj.Name)] = []
            simplefeature.take(obj, shape)
            return
        flat, steps = unfold(shape, obj.BendPoints, obj.FixedPoint, _factors(obj, shape))
        _STEPS[(obj.Document.Name, obj.Name)] = steps
        simplefeature.take(obj, flat)

    def steps(self, obj):
        key = (obj.Document.Name, obj.Name)
        if key not in _STEPS:
            self.execute(obj)
        return _STEPS[key]

    def onDocumentRestored(self, obj):
        from . import pointrefs
        pointrefs.restored(obj, _follow)

    def dumps(self):
        return None

    def loads(self, state):
        return None


class SWFold:
    def __init__(self, obj, unfold_obj):
        add = obj.addProperty
        add("App::PropertyLink", "Unfold", GROUP, "The Unfold this folds back")
        add("App::PropertyString", "FixedFace", GROUP, "Fixed face as picked")
        add("App::PropertyVector", "FixedPoint", GROUP, "A point on the fixed face")
        add("App::PropertyStringList", "Bends", GROUP, "Bends to fold")
        obj.Unfold = unfold_obj
        obj.Proxy = self

    def execute(self, obj):
        unf, base = obj.Unfold, obj.BaseFeature
        if unf is None or base is None or unf.BaseFeature is None:
            raise ValueError("Fold: needs an Unfold before it")
        from . import simplefeature        # take: a part begun on the Front Plane has a Placement, the step gets it too
        _follow(obj)
        current = base.Shape.copy()
        if not obj.Bends:
            simplefeature.take(obj, current)
            return
        steps = unf.Proxy.steps(unf)
        result = fold(unf.BaseFeature.Shape.copy(), unf.Shape.copy(), current, steps)
        # bends of the Unfold left out stay flat
        keep = [(p, s["bend"].K) for n, p, s in zip(unf.Bends, unf.BendPoints, steps) if n not in obj.Bends]
        if keep:
            result, _steps = unfold(result, [p for p, _k in keep], unf.FixedPoint, [k for _p, k in keep])
        # a different fixed face: that face stays where it is in the flat shape
        if obj.FixedFace and obj.FixedFace != unf.FixedFace and keep == []:
            # the face at the fixed point (the name was the flat shape's when picked: an edit renumbers it)
            from .smnormalcut import face_at
            i = face_at(current, obj.FixedPoint) if obj.FixedPoint.Length > 1e-12 else None
            result = _hold(result, current, "Face%d" % (i + 1) if i is not None else obj.FixedFace, steps)
        simplefeature.take(obj, result)

    def onDocumentRestored(self, obj):
        from . import pointrefs
        pointrefs.restored(obj, _follow)

    def dumps(self):
        return None

    def loads(self, state):
        return None


def _hold(result, flat, face_name, steps):
    """result moved so that the face picked on the flat shape stays where it is."""
    try:
        face = flat.getElement(face_name)
    except Exception:
        return result
    if face.Surface.TypeId != "Part::GeomPlane":
        return result
    p = inside_point(face)
    q = next((p + (v.Point - p) * 0.5 for v in face.Vertexes
              if (v.Point - p).Length > 1e-3 and face.isInside(p + (v.Point - p) * 0.5, 1e-6, True)), None)
    if q is None:
        return result
    n = face.normalAt(0, 0)
    a, b = point_back(steps, p), point_back(steps, q)
    folded = next((f for f in result.Faces if f.Surface.TypeId == "Part::GeomPlane"
                   and f.isInside(a, 1e-5, True) and f.isInside(b, 1e-5, True)), None)
    if folded is None:
        return result
    m = folded.normalAt(0, 0)
    x1, x2 = (b - a).normalize(), (q - p).normalize()
    rot = App.Rotation(x2, n.cross(x2), n, "ZXY").multiply(App.Rotation(x1, m.cross(x1), m, "ZXY").inverted())
    out = result.copy()
    out.transformShape(App.Placement(p - rot.multVec(a), rot).toMatrix())
    return out


def _icon(name):
    try:
        import SheetMetalTools
        return os.path.join(SheetMetalTools.icons_path, name + ".svg")
    except Exception:
        return ""


class ViewProviderUnfold:
    ICON = "SheetMetal_UnfoldUnattended"

    def __init__(self, vobj):
        vobj.Proxy = self

    def attach(self, vobj):
        self.Object = vobj.Object

    def getIcon(self):
        return _icon(self.ICON)

    def setEdit(self, vobj, mode=0):
        if mode != 0:
            return None
        obj = vobj.Object
        obj.Document.openTransaction("Edit " + obj.Label)
        try:
            Gui.Control.showDialog((FoldPanel if is_fold(obj) else UnfoldPanel)(obj, False))
        except BaseException:
            try:
                obj.Document.abortTransaction()
            except Exception:
                pass
            raise
        return True

    def unsetEdit(self, vobj, mode=0):
        return False

    def doubleClicked(self, vobj):
        Gui.ActiveDocument.setEdit(vobj.Object.Name, 0)
        return True

    def dumps(self):
        return None

    def loads(self, state):
        return None


class ViewProviderFold(ViewProviderUnfold):
    ICON = "SheetMetal_Refold"


def is_unfold(obj):
    return type(getattr(obj, "Proxy", None)).__name__ == "SWUnfold"


def is_fold(obj):
    return type(getattr(obj, "Proxy", None)).__name__ == "SWFold"


def open_unfold(body):
    """The last Unfold of body not yet folded back, else None."""
    folded = {o.Unfold for o in body.Group if is_fold(o) and o.Unfold is not None}
    return next((o for o in reversed(body.Group) if is_unfold(o) and o not in folded), None)


def _new(body, name, proxy, vp):
    doc = body.Document
    base = body.Tip
    obj = doc.addObject("PartDesign::FeaturePython", name)
    proxy(obj)
    if App.GuiUp:
        vp(obj.ViewObject)
    body.addObject(obj)
    obj.Label = naming.next_label(doc, name)
    if base is not None:
        try:
            base.ViewObject.Visibility = False
        except Exception as _fw_err:
            _fw_log("smunfold.py:650", _fw_err)
    return obj


def make_unfold(body):
    obj = _new(body, "Unfold", SWUnfold, ViewProviderUnfold)
    obj.KFactor = _kfactor(body)
    return obj


def make_fold(body, unfold_obj):
    obj = _new(body, "Fold", lambda o: SWFold(o, unfold_obj), ViewProviderFold)
    obj.FixedFace = unfold_obj.FixedFace
    obj.FixedPoint = unfold_obj.FixedPoint
    return obj


# ================================================================ PropertyManagers
def _list(name, color, tip, rows=1):
    w = QtWidgets.QListWidget()
    w.setObjectName(name)
    w.setToolTip(tip)
    w.setMaximumHeight(22 + 18 * rows)
    if color == "#d6ecff":
        pmboxes.mark(w, True)        # the active box: SolidWorks 2024's light blue (pmboxes)
    else:
        w.setStyleSheet("QListWidget { background: %s; }" % color)
    return w


class _DeleteKey(QtCore.QObject):
    def __init__(self, panel):
        super().__init__()
        self.panel = panel

    def eventFilter(self, watched, event):
        if not isinstance(event, QtCore.QEvent):
            return False        # a stale PySide wrapper (QLayoutItem etc.) can arrive here
        if event.type() == QtCore.QEvent.KeyPress and event.key() in (QtCore.Qt.Key_Delete, QtCore.Qt.Key_Backspace):
            self.panel.remove_current(watched)
            return True
        if event.type() == QtCore.QEvent.FocusIn:
            self.panel.set_active(watched)
        return False


class UnfoldPanel:
    """The Unfold PropertyManager: Fixed face, Bends to unfold, Collect All Bends."""
    TITLE = "Unfold"
    ICON = "SheetMetal_UnfoldUnattended"
    BENDS = "Bends to unfold:"
    PREFIX = "SWSMUnfold"
    HINT_FACE = "Select a face that stays fixed when the bends are unfolded."
    HINT_BENDS = "Select the bends to unfold, or click Collect All Bends."

    def __init__(self, obj, new):
        global _LAST
        _LAST = self
        self.obj = obj
        self.new = new
        self.body = _body_of(obj)
        box = _box("Selections")
        f = box.layout()
        f.addRow(QtWidgets.QLabel("Fixed face:"))
        self.face = _list(self.PREFIX + "FixedFace", "#d6ecff", "Fixed face: the face that stays where it is")
        f.addRow(self.face)
        f.addRow(QtWidgets.QLabel(self.BENDS))
        self.bends = _list(self.PREFIX + "Bends", "#ffd6ec", self.BENDS.rstrip(":"), rows=4)
        f.addRow(self.bends)
        self.collect = QtWidgets.QPushButton("Collect All Bends")
        self.collect.setObjectName("SWSMCollectBends")
        self.collect.clicked.connect(self.collect_all)
        f.addRow(self.collect)
        self.error = error_label()
        f.addRow(self.error)
        box.setProperty("swstyle_pm_title", self.TITLE)
        box.setProperty("swstyle_pm_icon", self.ICON)
        self.form = [box]
        self.keys = _DeleteKey(self)
        for w in (self.face, self.bends):
            w.installEventFilter(self.keys)
        if obj.FixedFace:
            self.face.addItem(obj.FixedFace)
        for n in obj.Bends:
            self.bends.addItem(n)
        self.active = self.bends if obj.FixedFace else self.face
        self._mark()
        self._report()
        Gui.Selection.clearSelection()
        Gui.Selection.addObserver(self)

    # ---------------------------------------------------------------- lists
    def set_active(self, w):
        if w in (self.face, self.bends):
            self.active = w
            self._mark()

    def _mark(self):
        for w in (self.face, self.bends):
            w.setProperty("swstyle_active", w is self.active)
            w.setFrameShape(QtWidgets.QFrame.Box if w is self.active else QtWidgets.QFrame.StyledPanel)

    def remove_current(self, w):
        row = w.currentRow()
        if row < 0:
            return
        if w is self.face:
            self.face.clear()
            self.obj.FixedFace = ""
        else:
            names, points = list(self.obj.Bends), list(self._points())
            del names[row], points[row]
            self._set_bends(names, points)
        self._apply()

    # ---------------------------------------------------------------- picks
    def addSelection(self, doc, name, sub, point):
        if sub.startswith("Face"):
            at = App.Vector(*point) if point else None
            QtCore.QTimer.singleShot(0, lambda: self._picked(doc, name, sub, at))

    def _base_shape(self):
        return self.obj.BaseFeature.Shape

    def _points(self):
        return self.obj.BendPoints

    def _set_bends(self, names, points):
        self.obj.Bends = names
        self.obj.BendPoints = points

    def _steps(self):
        return _STEPS.get((self.obj.Document.Name, self.obj.Name), [])

    def _to_base(self, p):
        """A point picked on the preview -> the part before this feature."""
        return point_back(self._steps(), p)

    def _picked(self, doc_name, name, sub, at):
        from . import smedgegeom
        at = smedgegeom.click(doc_name, name, sub, at)
        try:
            Gui.Selection.clearSelection()
        except Exception as _fw_err:
            _fw_log("smunfold.py:792", _fw_err)
        picked = App.getDocument(doc_name).getObject(name)
        if picked is None or picked.Shape.isNull():
            return
        face = picked.Shape.getElement(sub)
        if at is None:
            at = inside_point(face)
        p = self._to_base(at) if picked is self.obj else at
        if self.active is self.face:
            if face.Surface.TypeId != "Part::GeomPlane":
                self.error.setText("The fixed face must be a flat face.")
                self.error.show()
                return
            self._fixed(p)
        else:
            self._toggle_bend(picked, face, at, p)
        self._apply()

    def _fixed(self, p):
        base = self._base_shape()
        name = next(("Face%d" % i for i, f in enumerate(base.Faces, 1)
                     if f.Surface.TypeId == "Part::GeomPlane" and f.isInside(p, 1e-5, True)), "")
        self.obj.FixedFace = name
        self.obj.FixedPoint = p
        self.face.clear()
        self.face.addItem(name)
        self.set_active(self.bends)

    def _toggle_bend(self, picked, face, at, p):
        names, points = list(self.obj.Bends), list(self._points())
        # a bend already flat in the preview: pick it again to take it out
        for i, step in enumerate(self._steps()):
            if picked is self.obj and step["strip"].isInside(at, TOL, True):
                del names[i], points[i]
                self._set_bends(names, points)
                return
        base = self._base_shape()
        found = find_bend(base, p) if face.Surface.TypeId == "Part::GeomCylinder" else None
        if found is None:
            self.error.setText("Select a bend.")
            self.error.show()
            return
        for n, q in bend_names(self.body, self.obj, base):
            hit = find_bend(base, q)
            if hit is not None and any(f.isSame(g) for f in hit[1] for g in found[1]):
                if n in names:
                    i = names.index(n)
                    del names[i], points[i]
                else:
                    names.append(n)
                    points.append(q)
                break
        self._set_bends(names, points)

    def collect_all(self):
        allb = bend_names(self.body, self.obj, self._base_shape())
        self._set_bends([n for n, _p in allb], [p for _n, p in allb])
        self._apply()

    # ---------------------------------------------------------------- result
    def _apply(self):
        self.bends.clear()
        for n in self.obj.Bends:
            self.bends.addItem(n)
        self.obj.touch()
        self.obj.Document.recompute()
        self._report()

    def _report(self):
        if "Invalid" in self.obj.State:
            self.error.setText(self.obj.getStatusString())
        elif not self.obj.FixedFace:
            self.error.setText(self.HINT_FACE)
        elif not self.obj.Bends:
            self.error.setText(self.HINT_BENDS)
        else:
            self.error.setText("")
        self.error.setVisible(bool(self.error.text()))
        return not self.error.text()

    def getStandardButtons(self):
        return QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel

    def _close(self):
        try:
            Gui.Selection.removeObserver(self)
        except Exception as _fw_err:
            _fw_log("smunfold.py:879", _fw_err)
        Gui.Control.closeDialog()
        try:
            if Gui.ActiveDocument.getInEdit() is not None:
                Gui.ActiveDocument.resetEdit()
        except Exception as _fw_err:
            _fw_log("smunfold.py:885", _fw_err)

    def accept(self):
        if not self._report():
            return False
        self.obj.Document.commitTransaction()
        self._close()
        return True

    def reject(self):
        doc = self.obj.Document
        base = self.obj.BaseFeature if self.new else None
        doc.abortTransaction()
        doc.recompute()
        if base is not None:
            try:
                base.ViewObject.Visibility = True
            except Exception as _fw_err:
                _fw_log("smunfold.py:903", _fw_err)
        self._close()
        return True


class FoldPanel(UnfoldPanel):
    """The Fold PropertyManager: Fixed face, Bends to fold, Collect All Bends (the Unfold's bends)."""
    TITLE = "Fold"
    ICON = "SheetMetal_Refold"
    BENDS = "Bends to fold:"
    PREFIX = "SWSMFold"
    HINT_FACE = "Select a face that stays fixed when the bends are folded."
    HINT_BENDS = "Select the bends to fold, or click Collect All Bends."

    def _points(self):
        unf = self.obj.Unfold
        return [dict(zip(unf.Bends, unf.BendPoints))[n] for n in self.obj.Bends]

    def _set_bends(self, names, points):
        self.obj.Bends = names

    def _to_base(self, p):
        return p

    def _toggle_bend(self, picked, face, at, p):
        unf = self.obj.Unfold
        names = list(self.obj.Bends)
        hit = None
        for n, q, step in zip(unf.Bends, unf.BendPoints, unf.Proxy.steps(unf)):
            if n not in names and step["strip"].isInside(at, TOL, True):
                hit = n             # a bend still flat
                break
            if n in names and face.Surface.TypeId == "Part::GeomCylinder":
                found = find_bend(unf.BaseFeature.Shape, q)
                if found is not None and _coaxial(face, found[1][0]) and \
                        any(abs(face.Surface.Radius - f.Surface.Radius) < 1e-6 for f in found[0] + found[1]):
                    hit = n         # a bend folded again: pick it to leave it flat
                    break
        if hit is None:
            self.error.setText("Select a bend of %s." % unf.Label)
            self.error.show()
            return
        if hit in names:
            names.remove(hit)
        else:
            names.append(hit)
        self.obj.Bends = [n for n in unf.Bends if n in names]

    def collect_all(self):
        self.obj.Bends = list(self.obj.Unfold.Bends)
        self._apply()


# ================================================================ commands
def _sheet_body():
    if App.ActiveDocument is None or smflatten.blocked():
        return None
    try:
        if Gui.Control.activeDialog():
            return None
    except Exception as _fw_err:
        _fw_log("smunfold.py:964", _fw_err)
    return smflatten._body()


def _prepicked():
    """Faces picked before the command, in order: SolidWorks puts the first in Fixed face and the rest
    (bend faces) in the bends box (commands pkg194)."""
    out = []
    for s in Gui.Selection.getSelectionEx():
        for sub, p in zip(s.SubElementNames, s.PickedPoints or [None] * len(s.SubElementNames)):
            if sub.startswith("Face"):
                out.append((s.Object.Document.Name, s.Object.Name, sub, App.Vector(p) if p is not None else None))
    return out


def _feed(panel, picks):
    for doc_name, name, sub, at in picks:
        try:
            panel._picked(doc_name, name, sub, at)
        except Exception as error:
            App.Console.PrintLog("FreeCAD: pre-pick %s not taken: %s\n" % (sub, error))


def start_unfold():
    body = _sheet_body()
    if body is None:
        return
    picks = _prepicked()
    doc = body.Document
    doc.openTransaction("Unfold")
    try:
        obj = make_unfold(body)
        doc.recompute()
        panel = UnfoldPanel(obj, True)
        Gui.Control.showDialog(panel)
    except BaseException:
        try:
            doc.abortTransaction()
        except Exception:
            pass
        raise
    _feed(panel, picks)


def start_fold():
    body = _sheet_body()
    unf = open_unfold(body) if body is not None else None
    if unf is None:
        return
    doc = body.Document
    doc.openTransaction("Fold")
    try:
        picks = _prepicked()
        obj = make_fold(body, unf)
        doc.recompute()
        panel = FoldPanel(obj, True)
        Gui.Control.showDialog(panel)
    except BaseException:
        try:
            doc.abortTransaction()
        except Exception:
            pass
        raise
    _feed(panel, picks)


class UnfoldCommand:
    def GetResources(self):
        return {"Pixmap": _icon("SheetMetal_UnfoldUnattended"), "MenuText": "Unfold",
                "ToolTip": "Flattens the bends you pick, to add cuts across them."}

    def IsActive(self):
        return _sheet_body() is not None

    def Activated(self):
        start_unfold()


class FoldCommand:
    def GetResources(self):
        return {"Pixmap": _icon("SheetMetal_Refold"), "MenuText": "Fold",
                "ToolTip": "Folds back bends that were unfolded."}

    def IsActive(self):
        body = _sheet_body()
        return body is not None and open_unfold(body) is not None

    def Activated(self):
        start_fold()


def register():
    if UNFOLD not in Gui.listCommands():
        Gui.addCommand(UNFOLD, UnfoldCommand())
        Gui.addCommand(FOLD, FoldCommand())
