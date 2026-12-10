# SPDX-License-Identifier: LGPL-2.1-or-later
"""domecurved-050: Dome on faces that are not flat.

SolidWorks' Dome goes on planar AND non-planar faces (a patch of a cylinder wall, a cone, a
freeform face), with Elliptical dome offered "for cylindrical or curved models". FreeWorks' Dome
took flat faces only: "Dome needs a flat face".

With this on, a curved face gets a dome too. The dome rises along the Direction (when empty: the
face's normal at the point of the face nearest its centroid). Seen along that direction, the dome
has the same shape as on a flat face: a sphere cap (or the half ellipsoid, or the Continuous
pillow) over the face's outline, its Distance high over that point and down to nothing at the
outline point furthest out. Each point of the face is lifted along the direction by the dome's
height over it, so the dome follows the curve of the face underneath. A Constraint point sets the
height as before; Reverse Direction cuts the dome into the face. Flat faces go to the old code.

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/DomeCurvedFaces (bool; read at start-up).
directfeatures.py is not edited: the Dome Spec's compute is wrapped at start-up.
"""
import math

import FreeCAD as App

PARAM = "DomeCurvedFaces"
ORIGINAL = {}
V = App.Vector
GRID = 49


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


# --------------------------------------------------------------------------- plain math
def sphere_height(h, rho):
    """The dome's height over a point r from its centre (sphere cap: h at the centre, 0 at rho). Past the sphere's
    edge it carries on falling (a smooth surface to cut back)."""
    big = (rho * rho + h * h) / (2.0 * h)

    def f(x, y):
        r2 = x * x + y * y
        if r2 <= big * big:
            return math.sqrt(big * big - r2) - (big - h)
        return -(big - h) - (math.sqrt(r2) - big)
    return f


def ellipse_height(h, rho):
    """Half ellipsoid of revolution: h at the centre, 0 at rho (falls on below past rho)."""
    def f(x, y):
        s = (x * x + y * y) / (rho * rho)
        return h * math.sqrt(1.0 - s) if s <= 1.0 else -h * math.sqrt(s - 1.0)
    return f


def pillow_height(h, a, b, x0=0.0, y0=0.0):
    """Continuous dome: h at the middle of the a x b half-extents, 0 along their edges."""
    def f(x, y):
        return h * (1 - ((x - x0) / a) ** 2) * (1 - ((y - y0) / b) ** 2)
    return f


def cap_volume_sphere(h, rho):
    """Volume of a sphere cap of height h over a circle of radius rho (for the tests)."""
    return math.pi * h / 6.0 * (3 * rho * rho + h * h)


# --------------------------------------------------------------------------- the part
def frame(face, direction=None):
    """(centre point on the face, unit direction, u, v): the face's normal at the point nearest its centroid."""
    import Part
    com = face.CenterOfMass
    try:
        _dist, pairs, _info = face.distToShape(Part.Vertex(com))
        c0 = V(pairs[0][0])
    except Exception:
        c0 = face.Surface.value(*face.Surface.parameter(com))
    if direction is None:
        u, v = face.Surface.parameter(c0)
        d = V(face.normalAt(u, v))
    else:
        d = V(direction)
    d.normalize()
    ax = V(1, 0, 0) if abs(d.x) < 0.9 else V(0, 1, 0)
    ex = ax - d * ax.dot(d)
    ex.normalize()
    ey = d.cross(ex)
    ey.normalize()
    return c0, d, ex, ey


def _outline_xy(face, c0, ex, ey):
    pts = [v.Point for v in face.Vertexes]
    for e in face.Edges:
        pts += e.discretize(Number=65)
    return [((p - c0).dot(ex), (p - c0).dot(ey)) for p in pts]


def height_fn(obj, face, c0, ex, ey, h):
    xy = _outline_xy(face, c0, ex, ey)
    if getattr(obj, "Continuous", False):
        xs, ys = [p[0] for p in xy], [p[1] for p in xy]
        a, b = (max(xs) - min(xs)) / 2 * 1.02, (max(ys) - min(ys)) / 2 * 1.02
        if a > 1e-6 and b > 1e-6:
            return pillow_height(h, a, b, (max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2)
    rho = max(math.hypot(x, y) for x, y in xy)
    if rho < 1e-9:
        raise RuntimeError("The face is too small for a dome")
    return ellipse_height(h, rho) if getattr(obj, "Elliptical", False) else sphere_height(h, rho)


def lifted(face, c0, d, ex, ey, f, sign):
    """The solid between the face and the face lifted along sign * d by f (its dome)."""
    import Part
    s = face.Surface
    u0, u1, v0, v1 = face.ParameterRange
    du, dv = (u1 - u0) * 0.02, (v1 - v0) * 0.02
    rows, top = [], 0.0
    for i in range(GRID):
        u = u0 - du + (u1 - u0 + 2 * du) * i / (GRID - 1.0)
        row = []
        for j in range(GRID):
            v = v0 - dv + (v1 - v0 + 2 * dv) * j / (GRID - 1.0)
            p = s.value(u, v)
            q = p - c0
            z = f(q.dot(ex), q.dot(ey))
            top = max(top, z)
            row.append(p + d * (sign * z))
        rows.append(row)
    if top <= 1e-9:
        raise RuntimeError("Dome height must be more than 0")
    sheet = Part.BSplineSurface()
    sheet.interpolate(rows)
    reach = face.BoundBox.DiagonalLength + 4 * top + 10.0
    under = Part.Face(sheet).extrude(d * (-sign * reach))           # everything below the dome's surface
    over = face.extrude(d * (sign * (top * 1.5 + 1.0)))             # everything over the face, along d
    cap = under.common(over, 1e-6)
    if cap.isNull() or not cap.Solids or cap.Volume < 1e-9:
        raise RuntimeError("The dome could not be made on this face")
    return cap.Solids[0] if len(cap.Solids) == 1 else cap.Solids[0].fuse(cap.Solids[1:])


def compute(obj, base):
    from . import directfeatures as df
    import Part
    picked = df.sf.elements(obj, "Faces")
    if not picked or all(isinstance(face.Surface, Part.Plane) for _, face in picked):
        return ORIGINAL["compute"](obj, base)
    point = df._constraint_point(obj)
    chosen = df._pick_direction(obj)
    adds, cuts = [], []
    for _, face in picked:
        c0, d, ex, ey = frame(face)
        if chosen is not None:
            c0, d, ex, ey = frame(face, chosen if chosen.dot(d) >= 0 else chosen * -1)
        height, reverse = float(obj.Distance), bool(obj.Reverse)
        if point is not None:
            signed = (point - c0).dot(d)
            height, reverse = abs(signed), signed < 0
        if height <= 0:
            raise RuntimeError("Dome height must be more than 0")
        f = height_fn(obj, face, c0, ex, ey, height)
        cap = lifted(face, c0, d, ex, ey, f, -1.0 if reverse else 1.0)
        (cuts if reverse else adds).append(cap)
    result = base
    if adds:
        result = result.fuse(adds, 1e-6)
    if cuts:
        result = result.cut(cuts, 1e-6)
    try:
        clean = result.removeSplitter()
        if clean.isValid():
            result = clean
    except Exception:
        pass
    return result, Part.makeCompound(adds + cuts)


TIP = "Faces to put a dome on: flat or curved (the dome rises along the Direction, the face's normal when empty)"


def install():
    """Wrap directfeatures.DOME.compute; True when on."""
    if not enabled():
        return False
    from . import directfeatures as df
    if df.DOME.compute is not compute:
        ORIGINAL.setdefault("compute", df.DOME.compute)
        df.DOME.compute = compute
    for fl in df.DOME.fields:
        if fl.name == "Faces":
            fl.tip = TIP
    return True
