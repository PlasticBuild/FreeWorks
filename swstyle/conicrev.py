# SPDX-License-Identifier: LGPL-2.1-or-later
"""conicrev-050: Asymmetric and conic fillets on round edges.

SolidWorks' Fillet makes its Asymmetric fillet and its profiles (Conic Rho, Conic Radius, Curvature
Continuous) on any edge: the rim of a round boss, the top of a shaft, the foot of a pin. FreeWorks'
own fillet (conicfillet.piece) made them on straight edges between flat faces only and refused the
rest: "Asymmetric and conic fillets are made on straight edges for now."

With this on, a round edge (a circle or an arc) between two faces that turn about the circle's own
axis with straight lines in their section (a flat face square to the axis, a cylinder or a cone on
that axis) gets the same profile: it is worked out in the section through the axis, exactly as on
a straight edge (Distance 1 on the edge's first face, Distance 2 on the other, measured along each
face), and turned round the axis along the edge, all the way for a full circle. Outside edges are
cut, inside edges filled, as before. Straight edges go to the old code; anything else is refused
with the old message. Overflow Keep edge / Keep surface stay with straight edges (round edges
take the default).

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/ConicFilletRound (bool; read at start-up).
conicfillet.py is not edited: piece is wrapped at start-up (conic_fillet looks it up at each call).
"""
import math

import FreeCAD as App

PARAM = "ConicFilletRound"
ORIGINAL = {}
V = App.Vector


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


# --------------------------------------------------------------------------- plain math (for the tests)
def spandrel(d1, d2, profile, rho=0.5):
    """(area, centroid along side 1, centroid along side 2) of the piece between a square corner and its profile:
    Circular (the quarter ellipse) or Conic Rho 0.5 (the parabola)."""
    if profile == "Circular":
        k = (10 - 3 * math.pi) / (12 - 3 * math.pi)
        return d1 * d2 * (1 - math.pi / 4), k * d1, k * d2
    if profile == "Conic Rho" and abs(rho - 0.5) < 1e-12:
        return d1 * d2 / 6.0, d1 / 5.0, d2 / 5.0
    raise ValueError("no closed form")


def ring_volume(area, centroid_radius, sweep_deg=360.0):
    """Pappus: a section of this area turned round the axis at this radius."""
    return area * centroid_radius * math.radians(sweep_deg)


# --------------------------------------------------------------------------- the part
def _coaxial(face, centre, axis):
    t = type(face.Surface).__name__
    if t == "Plane":
        n = V(face.Surface.Axis)
        n.normalize()
        return abs(abs(n.dot(axis)) - 1.0) < 1e-7
    if t in ("Cylinder", "Cone"):
        a = V(face.Surface.Axis)
        a.normalize()
        if abs(abs(a.dot(axis)) - 1.0) > 1e-7:
            return False
        p = V(face.Surface.Center) if t == "Cylinder" else V(face.Surface.Apex)
        off = p - centre
        return (off - axis * off.dot(axis)).Length < 1e-6
    return False


def round_edge(edge, faces):
    """(centre, unit axis, first point, sweep in degrees) of a circle / arc edge between turned faces, else None."""
    c = edge.Curve
    if type(c).__name__ != "Circle":
        return None
    centre, axis = V(c.Center), V(c.Axis)
    axis.normalize()
    if not all(_coaxial(f, centre, axis) for f in faces):
        return None
    sweep = math.degrees(edge.LastParameter - edge.FirstParameter)
    if edge.isClosed() or sweep >= 360.0 - 1e-7:
        sweep = 360.0
    return centre, axis, edge.valueAt(edge.FirstParameter), sweep


def piece(solid, edge, faces, d_first, d_second, profile, rho, conic_radius, symmetric_radius=None,
          chamfer_angle=0.0, overflow="Default", past=0.0):
    from . import conicfillet as cf
    if type(edge.Curve).__name__ in ("Line", "LineSegment"):
        return ORIGINAL["piece"](solid, edge, faces, d_first, d_second, profile, rho, conic_radius,
                                 symmetric_radius, chamfer_angle, overflow, past)
    ring = round_edge(edge, faces)
    if ring is None:
        return ORIGINAL["piece"](solid, edge, faces, d_first, d_second, profile, rho, conic_radius,
                                 symmetric_radius, chamfer_angle, overflow, past)       # its own message
    import Part
    centre, axis, p_start, sweep = ring
    t = edge.tangentAt(edge.FirstParameter)
    t.normalize()
    sides = []
    for f in faces:
        u, v = f.Surface.parameter(p_start)
        sides.append(cf._side(f, p_start, t, V(f.normalAt(u, v))))
    a, b = sides
    theta = a.getAngle(b)
    if theta < math.radians(1) or theta > math.radians(179):
        raise RuntimeError("An edge between (almost) flat faces cannot be filleted.")
    if symmetric_radius is not None:
        d_first = d_second = symmetric_radius / math.tan(theta / 2.0)
    if chamfer_angle:
        alpha = math.radians(chamfer_angle)
        if alpha + theta >= math.pi - 1e-6:
            raise RuntimeError("The chamfer angle does not meet the other face.")
        d_second = d_first * math.sin(alpha) / math.sin(math.pi - alpha - theta)
    p0 = p_start + a * d_first
    p2 = p_start + b * d_second
    for p in (p0, p2):
        r = p - centre
        if (r - axis * r.dot(axis)).Length < 1e-6:
            raise RuntimeError("The fillet reaches the axis: try smaller distances.")
    c = cf._curve(p0, p_start, p2, profile, rho, conic_radius, theta)
    wire = Part.Wire(Part.__sortEdges__([Part.LineSegment(p0, p_start).toShape(),
                                         Part.LineSegment(p_start, p2).toShape(), c.toShape()]))
    section = Part.Face(wire)
    # the section turns the way the edge runs: + about the axis when the edge's tangent is axis x radius
    radial = p_start - centre
    radial = radial - axis * radial.dot(axis)
    turn_axis = axis if axis.cross(radial).dot(t) > 0 else axis * -1
    ring_piece = section.revolve(centre, turn_axis, sweep)
    if ring_piece.ShapeType != "Solid" and ring_piece.Solids:
        ring_piece = ring_piece.Solids[0]
    inside = a + b
    inside.normalize()
    mid = edge.valueAt(0.5 * (edge.FirstParameter + edge.LastParameter))
    tm = edge.tangentAt(0.5 * (edge.FirstParameter + edge.LastParameter))
    tm.normalize()
    sm = []
    for f in faces:
        u, v = f.Surface.parameter(mid)
        sm.append(cf._side(f, mid, tm, V(f.normalAt(u, v))))
    inward = sm[0] + sm[1]
    inward.normalize()
    probe = mid + inward * (min(d_first, d_second) * 0.05)
    convex = solid.isInside(probe, 1e-7, True)
    return ring_piece, convex


def install():
    """Wrap conicfillet.piece; True when on."""
    if not enabled():
        return False
    from . import conicfillet
    if conicfillet.piece is not piece:
        ORIGINAL.setdefault("piece", conicfillet.piece)
        conicfillet.piece = piece
    return True
