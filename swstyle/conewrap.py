# SPDX-License-Identifier: LGPL-2.1-or-later
"""conewrap-050: Wrap, Analytical method, onto a conical face.

SolidWorks' Wrap has always wrapped onto cylindrical AND conical faces with the Analytical method
(Spline Surface came in 2017 for any other face; it projects and does not wrap around). FreeWorks'
Analytical wrap took cylinders and flat faces only and refused cones: "Analytical wraps cylindrical
and flat faces: pick Spline Surface for a cone face". Spline Surface does not unroll the sketch, so
text round a cone came out stretched.

With this on, Analytical wraps onto a cone the way a cone unrolls (its development), so nothing
stretches. The sketch is drawn on a plane tangent to the cone (or parallel to such a plane), as for
a cylinder. Each point keeps its distance from the cone's apex and its angle round the apex in that
plane: a point at distance rho from the apex and angle psi off the touching line lands on the cone
at slant distance rho, turned round the axis by psi / sin(half angle). Emboss and Deboss bands have
side walls square to the cone (between the cone and its offset); Scribe splits the face.
A sketch plane that is not tangent to the cone is refused with a message.

On unless User parameter:BaseApp/Preferences/Mod/FreeWorks/WrapConeAnalytical is off (bool; read at start-up).
wrap.py is not edited: its Spec's compute is wrapped at start-up (cylinders, flat faces and Spline Surface as before).
"""
import math

import FreeCAD as App

from . import bodynames
from .facemerge import tidy

PARAM = "WrapConeAnalytical"
ORIGINAL = {}
V = App.Vector


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, True)
    except Exception:
        return False


# --------------------------------------------------------------------------- plain math
def develop(rho, psi, half_angle):
    """A point of the tangent plane (rho from the apex, psi radians off the touching line) to the cone:
    (slant distance from the apex, turn round the axis in radians)."""
    return rho, psi / math.sin(half_angle)


def sector_angle(half_angle):
    """The cone unrolled is a sector of this angle (radians): 2 pi sin(half angle)."""
    return 2 * math.pi * math.sin(half_angle)


def offset_shift(h, half_angle):
    """A cone pushed out square to itself by h: the same cone with its reference radius bigger by h / cos and its
    surface parameters shifted along the slant by -h tan (a point and its offset share u)."""
    return h / math.cos(half_angle), -h * math.tan(half_angle)


# --------------------------------------------------------------------------- the cone
class ConeUnroll:
    """Sketch points to the (u, v) parameters of the cone they wrap to."""

    def __init__(self, sketch, surface, face):
        import Part
        self.surface = surface
        place = sketch.Placement
        N = place.Rotation.multVec(V(0, 0, 1))
        N.normalize()
        self.apex = V(surface.Apex)
        alpha = abs(surface.SemiAngle)
        if alpha < 1e-9:
            raise RuntimeError("The cone has no taper")
        self.alpha = alpha
        # the touching line: where the cone's normal is the sketch plane's normal (either way round)
        u0, u1, v0, v1 = face.ParameterRange
        vm = 0.5 * (v0 + v1)
        best, bu = -1.0, 0.0
        for k in range(720):
            u = 2 * math.pi * k / 720.0
            dot = abs(surface.normal(u, vm).dot(N))
            if dot > best:
                best, bu = dot, u
        lo, hi = bu - math.pi / 360.0, bu + math.pi / 360.0
        g = (math.sqrt(5) - 1) / 2
        for _ in range(60):
            a, b = hi - g * (hi - lo), lo + g * (hi - lo)
            if abs(surface.normal(a, vm).dot(N)) > abs(surface.normal(b, vm).dot(N)):
                hi = b
            else:
                lo = a
        u_g = 0.5 * (lo + hi)
        if abs(surface.normal(u_g, vm).dot(N)) < 1 - 1e-6:
            raise RuntimeError("On a cone the sketch plane must be tangent to the cone (or parallel to such a plane)")
        # (only one line of the cone has its normal along N: the plane touches the cone there)
        self.N = N
        self.vm = vm
        self.u_g = u_g
        g_dir = surface.value(u_g, vm + 1.0) - surface.value(u_g, vm)
        g_dir.normalize()
        self.sv = 1.0
        if (surface.value(u_g, vm) - self.apex).dot(g_dir) < 0:
            g_dir, self.sv = g_dir * -1, -1.0
        self.g_dir = g_dir
        across = N.cross(g_dir)
        across.normalize()
        p0 = surface.value(u_g, vm)
        self.su = 1.0 if (surface.value(u_g + 1e-4, vm) - p0).dot(across) > 0 else -1.0
        self.across = across
        # v of the apex: the slant distance from the apex is (v - v_apex) * sv
        self.v_apex = vm - self.sv * (p0 - self.apex).Length
        self.Part = Part

    def uv(self, p):
        q = p - self.N * (p - self.apex).dot(self.N)          # onto the tangent plane (through the apex)
        d = q - self.apex
        rho = d.Length
        psi = math.atan2(d.dot(self.across), d.dot(self.g_dir)) if rho > 1e-12 else 0.0
        slant, turn = develop(rho, psi, self.alpha)
        return App.Base.Vector2d(self.u_g + self.su * turn, self.v_apex + self.sv * slant)


def _offset_cone(surface, h, probe):
    """surface pushed out by h along its own normal, and the v shift that keeps a point over its partner."""
    alpha = abs(surface.SemiAngle)
    dr, dv = offset_shift(h, alpha)
    u, v = probe
    p, n = surface.value(u, v), surface.normal(u, v)
    for sr, sv in ((1, 1), (1, -1), (-1, 1), (-1, -1)):
        s = surface.copy()
        try:
            s.Radius = surface.Radius + sr * dr
        except Exception:
            continue
        q = s.value(u, v + sv * dv)
        if (q - (p + n * h)).Length < 1e-6 * max(1.0, abs(h)):
            return s, sv * dv
    raise RuntimeError("The wrap could not be put on the cone")


def _band(wrap, region, unroll, h1, h2):
    """The solid between the cone pushed out by h1 and by h2 (along its own normal) under one sketch region."""
    import Part
    loops = [region.OuterWire] + [w for w in region.Wires if not w.isSame(region.OuterWire)]
    curves = [[wrap._curve2d(e, unroll) for e in w.OrderedEdges] for w in loops]
    probe = (unroll.u_g, unroll.vm)
    surfaces = []
    for h in (h1, h2):
        s, dv = _offset_cone(unroll.surface, h, probe)
        moved = []
        for loop in curves:
            row = []
            for c in loop:
                c2 = c.copy()
                c2.translate(App.Base.Vector2d(0, dv))
                row.append(c2)
            moved.append(row)
        surfaces.append((s, moved))
    faces = [wrap._face(s, [Part.Wire(wrap._on(c, s)) for c in moved]) for s, moved in surfaces]
    (s1, m1), (s2, m2) = surfaces
    for loop1, loop2 in zip(m1, m2):
        for e1, e2 in zip(wrap._on(loop1, s1), wrap._on(loop2, s2)):
            faces.append(Part.makeRuledSurface(e1, e2).Faces[0])
    shell = Part.makeShell(faces)
    from . import sewtol
    shell = sewtol.sew(shell)
    from . import safesolid
    solid = safesolid.solid(Part.Shell(shell.Faces) if shell.ShapeType != "Shell" else shell)
    fix = Part.ShapeFix.Shape(solid)
    fix.perform()
    solid = fix.shape()
    if solid.ShapeType != "Solid" and solid.Solids:
        solid = solid.Solids[0]
    if solid.Volume < 0:
        solid.reverse()
    return solid


def cone_tools(wrap, obj, base, face, sketch):
    surface = face.Surface
    unroll = ConeUnroll(sketch, surface, face)
    u0, u1, v0, v1 = face.ParameterRange
    um, vm = 0.5 * (u0 + u1), 0.5 * (v0 + v1)
    # out of the material along the surface's own normal: +1, else -1
    out = 1.0 if face.normalAt(um, vm).dot(surface.normal(um, vm)) > 0 else -1.0
    if obj.Reverse:
        out = -out
    t = obj.Thickness.Value
    if obj.WrapType == "Emboss":
        a, b = -out * wrap.OVERLAP, out * t
    else:
        a, b = -out * t, out * wrap.OVERLAP
    a, b = min(a, b), max(a, b)
    if obj.WrapType == "Scribe":
        loops = [w for region in wrap._regions(sketch, True) for w in region.Wires] + wrap.strokes(sketch)
        if not loops:
            raise RuntimeError("The sketch has nothing to scribe")
        return [], [unroll.Part.Wire(wrap._on([wrap._curve2d(e, unroll) for e in w.OrderedEdges], surface))
                    for w in loops]
    return [_band(wrap, region, unroll, a, b) for region in wrap._regions(sketch)], []


def compute(obj, base):
    from . import wrap
    picked = wrap.sf.elements(obj, "Sketch")
    sketch = picked[0][0] if picked else None
    face = wrap._target(obj, base)
    spline = getattr(obj, "WrapMethod", "Analytical") == "Spline Surface"
    if sketch is None or face is None or spline or type(face.Surface).__name__ != "Cone":
        return ORIGINAL["compute"](obj, base)
    import Part
    tools, lines = cone_tools(wrap, obj, base, face, sketch)
    if lines:
        pieces, _ = base.generalFuse([w for w in lines], 1e-6)
        solids = pieces.Solids
        if not solids:
            raise RuntimeError("The scribe lines could not be put on the face")
        return (solids[0] if len(solids) == 1 else bodynames.compound(solids)), None
    tool = tools[0] if len(tools) == 1 else Part.makeCompound(tools)
    result = base.fuse(tools, 1e-6) if obj.WrapType == "Emboss" else base.cut(tools, 1e-6)
    try:
        result = tidy(result)
    except Exception:
        pass
    return result, tool


TIP = ("Analytical: onto cylinders, cones and flat faces by unrolling. Spline Surface: onto any face "
       "(spheres, freeform), the sketch laid on it along its normal")


def install():
    """Wrap wrap.SPEC.compute; True when on."""
    if not enabled():
        return False
    from . import wrap
    if wrap.SPEC.compute is not compute:
        ORIGINAL.setdefault("compute", wrap.SPEC.compute)
        wrap.SPEC.compute = compute
    for f in wrap.SPEC.fields:
        if f.name == "WrapMethod":
            f.tip = TIP
    return True
