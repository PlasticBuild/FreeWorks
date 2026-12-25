# SPDX-License-Identifier: LGPL-2.1-or-later
"""Variable Size Fillet with other sections than a round one: two distances (Asymmetric), conics and
curvature continuous.

OpenCascade's variable fillet is round. These are made on straight edges between flat faces, where the
section's control points run straight (Straight transition) or along cubics (Smooth transition) from one
control point of the edge to the next, so the surface is one exact patch between two control points.
"""
import math

import Part

from . import conicfillet, keepover, roundprofile
from .facemerge import tidy

NODES = (0.0, 1.0 / 3.0, 2.0 / 3.0, 1.0)


def size_law(points, smooth):
    """The size at any fraction of the edge, from [(fraction, size)] of its control points."""
    from . import directfeatures
    if not smooth or len(points) < 3:
        return lambda f: directfeatures._radius_at(points, f)
    fine = directfeatures.smooth_law(points, between=2)     # four values on each of its cubics

    def at(f):
        i = next((k for k in range(0, len(fine) - 4, 3) if f <= fine[k + 3][0]), len(fine) - 4)
        four = fine[i:i + 4]
        t = (f - four[0][0]) / (four[3][0] - four[0][0])
        return sum(four[k][1] * math.prod((t - m) / (n - m) for m in NODES if m != n) for k, n in enumerate(NODES))
    return at


def _cubic(four):
    """The Bezier control values of the cubic through four values at NODES."""
    a, b, c, d = four
    return a, (a * -5.0 + b * 18.0 - c * 9.0 + d * 2.0) / 6.0, (a * 2.0 - b * 9.0 + c * 18.0 - d * 5.0) / 6.0, d


def _patch(sections):
    """The surface through four sections (B-spline curves alike but for their poles and weights)."""
    poles, weights = [], []
    for row in zip(*(zip(c.getPoles(), c.getWeights()) for c in sections)):
        w = _cubic([w for _p, w in row])
        p = _cubic([p * w for p, w in row])
        weights.append(w)
        poles.append([q * (1.0 / v) for q, v in zip(p, w)])
    n = sections[0].Degree
    s = Part.BSplineSurface()
    s.buildFromPolesMultsKnots(poles, [n + 1, n + 1], [4, 4], [0.0, 1.0], [0.0, 1.0], False, False, n, 3, weights)
    return s


def wedge(solid, edge, turned, law1, law2, smooth, profile, rho, conic_radius, reverse, past=0.0):
    """(the solid between the fillet and the edge, True if it is cut away). law1, law2: [(fraction, distance)]
    on the edge's first and second face; law2 None: law1 gives the radius of both. past: run on this far past
    both ends."""
    faces = solid.ancestorsOfType(edge, Part.Face)
    if reverse:
        faces = faces[::-1]
    start, end = edge.valueAt(edge.FirstParameter), edge.valueAt(edge.LastParameter)
    if turned:
        start, end = end, start
    t = (end - start).normalize()
    a, b = (conicfillet._side(f, (start + end) * 0.5, t, f.normalAt(0, 0)) for f in faces)
    theta = a.getAngle(b)
    if theta < math.radians(1) or theta > math.radians(179):
        raise RuntimeError("An edge between (almost) flat faces cannot be filleted.")
    k = 1.0 / math.tan(theta / 2.0) if law2 is None else 1.0
    one = size_law(law1, smooth)
    two = one if law2 is None else size_law(law2, smooth)
    knots = sorted({round(f, 9) for f, _r in law1 + (law2 or [])})
    if profile == "Conic Radius":       # its weight changes along the edge
        knots = [f0 + (f1 - f0) * j / 4.0 for f0, f1 in zip(knots, knots[1:]) for j in range(4)] + [1.0]
    top = [max(size(f) * k for f in knots) for size in (one, two)]
    if conicfillet.overflows(solid, edge, faces, *top):
        raise RuntimeError("The fillet does not fit on the faces beside the edge. Try smaller sizes.")

    ends = [(past, None)] * 2 if past else conicfillet.slanted_ends(solid, edge, faces, start, end - start,
                                                                    (a * top[0], b * top[1]))
    length = (end - start).Length
    knots = [-ends[0][0] / length] * bool(ends[0][0]) + knots + [1.0 + ends[1][0] / length] * bool(ends[1][0])

    def section(f):
        p = start + (end - start) * f
        f = min(max(f, 0.0), 1.0)
        c = conicfillet._curve(p + a * (one(f) * k), p, p + b * (two(f) * k), profile, rho, conic_radius, theta)
        return conicfillet._sweep_conic(c) if profile in ("Conic Rho", "Conic Radius") else c.toBSpline()
    rounds = []
    for f0, f1 in zip(knots, knots[1:]):
        four = [section(f0 + (f1 - f0) * n) for n in NODES]
        if len({c.Degree for c in four}) != 1:
            raise RuntimeError("No conic fits this conic radius along the whole edge.")
        rounds.append(_patch(four))

    def side(curves, corners):
        wire = curves + [Part.makeLine(p, q) for p, q in zip(corners, corners[1:])]
        return Part.Face(Part.Wire(Part.__sortEdges__(wire)))
    out = [s.toShape() for s in rounds]
    first, last = (start + (end - start) * f for f in (knots[0], knots[-1]))
    for u in (0.0, 1.0):
        out.append(side([s.uIso(u).toShape() for s in rounds], [rounds[0].value(u, 0.0), first, last, rounds[-1].value(u, 1.0)]))
    for s, v, p in ((rounds[0], 0.0, first), (rounds[-1], 1.0, last)):
        out.append(side([s.vIso(v).toShape()], [s.value(0.0, v), p, s.value(1.0, v)]))
    shell = Part.makeShell(out)
    shell.sewShape()
    tool = Part.makeSolid(shell)
    if tool.Volume < 0:
        tool.reverse()
    for _past, half in ends:
        if half is not None:
            tool = tool.common(half)
    middle = start + (end - start) * 0.5
    return tool, solid.isInside(middle + (a + b).normalize() * (min(one(0.5), two(0.5)) * k * 0.05), 1e-7, True)


def fillet(solid, edges, starts, law1, law2, smooth, profile, rho, conic_radius, reverse, tangent=False):
    """solid with the edges filleted; starts: V1 of each edge, or None where it is the edge's own start;
    law1, law2: a law for each edge."""
    from . import directfeatures
    if not conicfillet.supported(solid, edges):
        raise RuntimeError("Asymmetric and conic variable fillets need straight edges between flat faces.")
    if tangent and conicfillet.tangent_continued(solid, edges):
        raise RuntimeError("The edge runs on into a tangent one, where asymmetric and conic variable fillets cannot "
                           "follow. Turn Tangent propagation off to fillet the picked edges only.")

    def piece(k, past=0.0):
        return wedge(solid, edges[k], directfeatures._starts_at_end(edges[k], starts[k]), law1[k],
                     law2 and law2[k], smooth, profile, rho, conic_radius, reverse, past)
    alone = [piece(k) for k in range(len(edges))]
    corners = conicfillet.corner_pieces(solid, edges, [cut for _p, cut in alone], lambda k, past: piece(k, past)[0])
    pieces = alone + corners
    cuts, adds = ([p for p, cut in pieces if cut == kind] for kind in (True, False))
    out = solid.cut(cuts) if cuts else solid
    if adds:
        out = out.fuse(adds)
    out = tidy(out)
    # where an outside edge meets an inside one, a bit of the edge stays although every piece is there
    if not roundprofile.sound(solid, out) or keepover.active() and not roundprofile.made(solid, out, edges) \
            and not roundprofile.follows(solid, out, pieces):
        out = roundprofile.again(solid, edges, alone, corners)
        if out is None or not roundprofile.follows(solid, out, pieces):
            if profile == "Curvature Continuous" and len(edges) > 1:
                raise RuntimeError("The curvature continuous fillet could not be made where these edges meet. Try other "
                                   "sizes, or Conic Rho as the profile.")
            raise RuntimeError("The fillet could not be made at these sizes: try smaller ones.")
        out = tidy(out)
    return out.Solids[0] if len(out.Solids) == 1 else out
