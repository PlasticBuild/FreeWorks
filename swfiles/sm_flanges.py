# SPDX-License-Identifier: LGPL-2.1-or-later
"""SOLIDWORKS sheet metal features after the Base Flange: Edge Flange, Hem, Sketched Bend and Miter Flange.

Stock FreeCAD 1.1.4 has no sheet metal features (the SheetMetal workbench is an add-on), so each one is a
PartDesign::FeaturePython on the tree whose shape is made with Part. A plan (plain Python, below) turns the
feature's values into a list of steps; build() runs the steps on the shape before the feature.

The values are the PropertyManager fields of each feature, as the reader gives them in a tree row (r59 row
format, "kind" = sm_edge_flange / sm_hem / sm_sketched_bend / sm_miter_flange):

  sm_edge_flange   edge_mm [[x,y,z],[x,y,z]] (the selected edge), angle_deg (90), length (mm),
                   length_reference outer_virtual_sharp | inner_virtual_sharp | tangent_bend,
                   position material_inside | material_outside | bend_outside | virtual_sharp,
                   radius (bend radius; else the Sheet-Metal row's), reverse (flange the other way)
  sm_hem           edge_mm, hem_type closed | open | tear_drop | rolled, length, gap, angle_deg, radius,
                   position material_inside | material_outside, reverse
  sm_sketched_bend parents [sketch], line_mm [[..],[..]] (the bend line on the face), face_normal (outward
                   normal of the face the sketch is on), fixed_point_mm, angle_deg, radius,
                   position bend_centerline | material_inside | material_outside | bend_outside, reverse
  sm_miter_flange  parents [sketch], edge_mm (first edge), profile_mm [[x,y,z], ...] (open profile, model mm,
                   in the plane square to the edge at its first point), gap, position, reverse

Thickness, default bend radius and K-factor come from the Sheet-Metal row (FwSheetThickness / FwBendRadius /
FwKFactor on the Base Flange, r51). Not modelled: corner and bend reliefs, flanges shorter than their edge
(offsets), miter flanges over more than one edge (the first edge only; the row says "partial").

Plan steps (all vectors model mm):
  ("cut", o, a, b, c)        remove the box o + [0,1]a + [0,1]b + [0,1]c
  ("box", o, a, b, c)        add that box
  ("bend", C, k, r0, ri, ro, w, theta_deg)
                             add the ring sector about the axis through C along k (unit), from radial
                             direction r0 (unit), radii ri..ro, width w along k, turned theta_deg (right hand
                             about k)
  ("keep", T, s)             keep only the part with (p - T).s <= 0 (the fixed side of a sketched bend)
  ("move", T, s, BA, M)      the part with (p - T).s >= BA, moved by the rigid map M (origin, x, y, z columns)
  ("prism", polygon, u, w)   add the closed polygon (model points) extruded w along u
"""

import math

EPS = 1e-6
POSITIONS = ("material_inside", "material_outside", "bend_outside", "virtual_sharp", "bend_centerline")


# ---------------------------------------------------------------- vectors on tuples (no FreeCAD needed)
def add(a, b):
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def mul(a, k):
    return (a[0] * k, a[1] * k, a[2] * k)


def dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def norm(a):
    return math.sqrt(dot(a, a))


def unit(a):
    n = norm(a)
    if n < EPS:
        raise ValueError("zero-length direction")
    return mul(a, 1.0 / n)


def rotate(v, k, deg):
    """v turned deg about the unit axis k (Rodrigues)."""
    t = math.radians(deg)
    c, s = math.cos(t), math.sin(t)
    return add(add(mul(v, c), mul(cross(k, v), s)), mul(k, dot(k, v) * (1 - c)))


# ---------------------------------------------------------------- shared bend
def setback(position, theta_deg, radius, thickness, k_factor=0.5):
    """How far behind the reference line (edge or bend line) the bend starts, along the plate."""
    half = math.tan(math.radians(theta_deg) / 2.0) if theta_deg < 179.999 else None
    if position in ("material_inside", "virtual_sharp"):
        return (radius + thickness) * half if half is not None else radius + thickness
    if position == "material_outside":
        return radius * half if half is not None else 0.0
    if position == "bend_outside":
        return 0.0
    if position == "bend_centerline":
        return bend_allowance(theta_deg, radius, thickness, k_factor) / 2.0
    raise ValueError("position %r" % (position,))


def bend_allowance(theta_deg, radius, thickness, k_factor):
    """Developed length of the bend along the neutral line (the flat pattern's)."""
    return math.radians(theta_deg) * (radius + k_factor * thickness)


def bend_frame(E0, E1, n, s, thickness, radius, theta_deg, d):
    """The bend at the edge E0-E1 of a plate whose face with outward normal n holds the edge, s the outward
    normal of the side face. The plate is cut back d from the edge; the bend turns toward n.
    Returns dict: u, w, C (axis point at E0's end), k (axis), r0, r1 (radial at start / end), f (flange
    direction), Q (flange start on its inner face)."""
    u = unit(sub(E1, E0))
    w = norm(sub(E1, E0))
    n, s = unit(n), unit(s)
    T = sub(E0, mul(s, d))
    C = add(T, mul(n, radius))
    r0 = mul(n, -1.0)
    k = unit(cross(r0, s))
    r1 = rotate(r0, k, theta_deg)
    f = rotate(s, k, theta_deg)
    Q = add(C, mul(r1, radius))
    return {"u": u, "w": w, "C": C, "k": k, "r0": r0, "r1": r1, "f": f, "Q": Q, "T": T, "s": s, "n": n}


def _bend_steps(fr, thickness, radius, theta_deg):
    """The bend sector, its axis along the edge (k may point either way along it)."""
    k, C, w = fr["k"], fr["C"], fr["w"]
    if dot(k, fr["u"]) < 0:
        # the sector is laid out from C along k: start it at the edge's other end
        C = add(C, mul(fr["u"], w))
    return [("bend", C, k, fr["r0"], radius, radius + thickness, w, theta_deg)]


def flange_length(length, reference, theta_deg, radius, thickness):
    """Straight flange length after the bend from SOLIDWORKS' Length and its reference."""
    half = math.tan(math.radians(min(theta_deg, 179.0)) / 2.0)
    if reference == "outer_virtual_sharp":
        return length - (radius + thickness) * half
    if reference == "inner_virtual_sharp":
        return length - radius * half
    if reference == "tangent_bend":
        return length
    raise ValueError("length_reference %r" % (reference,))


# ---------------------------------------------------------------- plans
def plan_edge_flange(row, geom, sheet):
    """geom: {"E0", "E1", "n" (outward normal of the big face the flange bends toward), "s" (outward normal of
    the side face)} found on the shape; sheet: {"thickness", "radius", "k_factor"}."""
    t = float(sheet["thickness"])
    R = float(row.get("radius") or sheet["radius"])
    theta = float(row.get("angle_deg", 90.0))
    position = row.get("position", "material_inside")
    E0, E1, n, s = geom["E0"], geom["E1"], geom["n"], geom["s"]
    if row.get("reverse"):
        # flange the other way: the opposite face is the inner one
        E0, E1, n = sub(E0, mul(unit(n), t)), sub(E1, mul(unit(n), t)), mul(n, -1.0)
    d = setback(position, theta, R, t, sheet.get("k_factor", 0.5))
    fr = bend_frame(E0, E1, n, s, t, R, theta, d)
    Ls = flange_length(float(row["length"]), row.get("length_reference", "outer_virtual_sharp"), theta, R, t)
    if Ls < -EPS:
        raise ValueError("flange length %.4g is shorter than its bend" % row["length"])
    steps = []
    if d > EPS:
        steps.append(("cut", fr["T"], mul(fr["s"], d + 1e-3), mul(fr["n"], -t), mul(fr["u"], fr["w"])))
    elif d < -EPS:
        steps.append(("box", add(fr["T"], mul(fr["s"], 0.0)), mul(fr["s"], -d), mul(fr["n"], -t),
                      mul(fr["u"], fr["w"])))
    steps += _bend_steps(fr, t, R, theta)
    if Ls > EPS:
        steps.append(("box", fr["Q"], mul(fr["f"], Ls), mul(fr["r1"], t), mul(fr["u"], fr["w"])))
    return steps, fr


def plan_hem(row, geom, sheet):
    t = float(sheet["thickness"])
    kind = row.get("hem_type", "closed")
    gap = float(row.get("gap") or 0.0)
    if kind == "closed":
        R, theta = max(gap / 2.0, 0.01), 180.0
    elif kind == "open":
        R, theta = max(gap / 2.0, 0.01), 180.0
    elif kind in ("tear_drop", "rolled"):
        R, theta = float(row["radius"]), float(row["angle_deg"])
    else:
        raise ValueError("hem_type %r" % (kind,))
    position = row.get("position", "material_inside")
    E0, E1, n, s = geom["E0"], geom["E1"], geom["n"], geom["s"]
    if row.get("reverse"):
        E0, E1, n = sub(E0, mul(unit(n), t)), sub(E1, mul(unit(n), t)), mul(n, -1.0)
    if position == "material_inside":
        d = R + t
    elif position == "material_outside":
        d = 0.0
    else:
        raise ValueError("hem position %r" % (position,))
    fr = bend_frame(E0, E1, n, s, t, R, theta, d)
    Ls = 0.0 if kind == "rolled" else float(row.get("length") or 0.0)
    steps = []
    if d > EPS:
        steps.append(("cut", fr["T"], mul(fr["s"], d + 1e-3), mul(fr["n"], -t), mul(fr["u"], fr["w"])))
    steps += _bend_steps(fr, t, R, theta)
    if Ls > EPS:
        steps.append(("box", fr["Q"], mul(fr["f"], Ls), mul(fr["r1"], t), mul(fr["u"], fr["w"])))
    return steps, fr


def plan_sketched_bend(row, geom, sheet):
    """geom: {"L0", "L1" (the bend line, on the face with outward normal n), "n", "fixed" (a point on the fixed
    side), "u_range" (min, max of the plate along the line, from L0), "beyond" (how far the plate reaches past
    the line on the moving side)}."""
    t = float(sheet["thickness"])
    R = float(row.get("radius") or sheet["radius"])
    K = float(sheet.get("k_factor", 0.5))
    theta = float(row.get("angle_deg", 90.0))
    position = row.get("position", "bend_centerline")
    L0, L1, n = geom["L0"], geom["L1"], unit(geom["n"])
    u = unit(sub(L1, L0))
    away = sub(L0, geom["fixed"])
    s = unit(sub(away, add(mul(u, dot(away, u)), mul(n, dot(away, n)))))
    if row.get("reverse"):
        L0, L1, n = sub(L0, mul(n, t)), sub(L1, mul(n, t)), mul(n, -1.0)
    a = setback(position, theta, R, t, K)
    BA = bend_allowance(theta, R, t, K)
    lo, hi = geom["u_range"]
    E0 = add(L0, mul(u, lo))                          # the bend starts a behind the line (T = line - a s)
    E1 = add(L0, mul(u, hi))
    fr = bend_frame(E0, E1, n, s, t, R, theta, a)
    T = fr["T"]
    # the flat plate beyond T + BA s moves rigidly onto the flange: (y, z, w) in (s, -n, u) -> (f, r1, u) at Q
    M = rigid_map(T, s, mul(n, -1.0), u, fr["Q"], fr["f"], fr["r1"], u, shift=BA)
    steps = [("keep", T, s)] + _bend_steps(fr, t, R, theta) + [("move", T, s, BA, M)]
    if geom.get("beyond") is not None and geom["beyond"] + a < BA - EPS:
        raise ValueError("the plate ends inside the bend")
    return steps, dict(fr, BA=BA, a=a)


def rigid_map(P, x0, y0, z0, Q, x1, y1, z1, shift=0.0):
    """The map p -> Q + x1 (px - shift) + y1 py + z1 pz with (px, py, pz) the coordinates of p - P in
    (x0, y0, z0): returned as (origin, X, Y, Z) of the affine map on model coordinates (columns)."""
    # p = P + x0 px + y0 py + z0 pz (orthonormal) -> image = Q - x1 shift + R (p - P), R = x1 x0^T + y1 y0^T + z1 z0^T
    def col(i):
        e = [0.0, 0.0, 0.0]
        e[i] = 1.0
        return add(add(mul(x1, x0[i]), mul(y1, y0[i])), mul(z1, z0[i]))
    X, Y, Z = col(0), col(1), col(2)
    RP = add(add(mul(X, P[0]), mul(Y, P[1])), mul(Z, P[2]))
    origin = sub(sub(Q, mul(x1, shift)), RP)
    return (origin, X, Y, Z)


def apply_map(M, p):
    o, X, Y, Z = M
    return add(o, add(add(mul(X, p[0]), mul(Y, p[1])), mul(Z, p[2])))


def thicken_polyline(points, normal, t, side=1.0):
    """An open polyline (model points, in the plane with this normal) thickened by t to one side (the left
    of its direction about normal for side = 1): the closed outline, miter joins at the corners."""
    normal = unit(normal)
    if len(points) < 2:
        raise ValueError("profile needs two points")
    segs = [unit(sub(points[i + 1], points[i])) for i in range(len(points) - 1)]
    offs = [mul(cross(normal, d), side * t) for d in segs]
    shifted = [add(points[0], offs[0])]
    for i in range(1, len(points) - 1):
        d0, d1 = segs[i - 1], segs[i]
        o0, o1 = offs[i - 1], offs[i]
        # line p + o0 + a d0 meets p + o1 + b d1
        cr = cross(d0, d1)
        if norm(cr) < EPS:
            shifted.append(add(points[i], o0))
            continue
        diff = sub(o1, o0)
        a = dot(cross(diff, d1), cr) / dot(cr, cr)
        shifted.append(add(add(points[i], o0), mul(d0, a)))
    shifted.append(add(points[-1], offs[-1]))
    return list(points) + list(reversed(shifted))


def plan_miter_flange(row, geom, sheet):
    """geom: {"E0", "E1"}; the profile lies in the plane square to the edge at E0."""
    t = float(sheet["thickness"])
    E0, E1 = geom["E0"], geom["E1"]
    u = unit(sub(E1, E0))
    w = norm(sub(E1, E0))
    gap = float(row.get("gap") or 0.0)
    side = -1.0 if row.get("reverse") else 1.0
    outline = thicken_polyline([tuple(p) for p in row["profile_mm"]], u, t, side)
    start = [add(p, mul(u, gap / 2.0)) for p in outline]
    return [("prism", start, u, max(w - gap, EPS))], {"u": u, "w": w}


PLANS = {"sm_edge_flange": plan_edge_flange, "sm_hem": plan_hem, "sm_sketched_bend": plan_sketched_bend,
         "sm_miter_flange": plan_miter_flange}


# ---------------------------------------------------------------- FreeCAD
def _V(p):
    import FreeCAD as App
    return App.Vector(*p)


def _box(o, a, b, c):
    import FreeCAD as App
    import Part
    m = App.Matrix(a[0], b[0], c[0], o[0], a[1], b[1], c[1], o[1], a[2], b[2], c[2], o[2], 0, 0, 0, 1)
    return Part.makeBox(1, 1, 1).transformGeometry(m)


def _sector(C, k, r0, ri, ro, w, theta):
    import Part
    p = [add(C, mul(r0, ri)), add(C, mul(r0, ro)), add(add(C, mul(r0, ro)), mul(k, w)),
         add(add(C, mul(r0, ri)), mul(k, w))]
    face = Part.Face(Part.makePolygon([_V(q) for q in p + p[:1]]))
    return face.revolve(_V(C), _V(k), theta)


def _halfspace(T, s, size, keep_below):
    """A big box on one side of the plane through T with normal s."""
    s = unit(s)
    k = (1.0, 0.0, 0.0) if abs(s[0]) < 0.9 else (0.0, 1.0, 0.0)
    a = unit(cross(s, k))
    b = cross(s, a)
    o = add(add(T, mul(a, -size)), mul(b, -size))
    if keep_below:
        o = sub(o, mul(s, 2 * size))
    return _box(o, mul(s, 2 * size), mul(a, 2 * size), mul(b, 2 * size))


def build(steps, base):
    """Runs the plan's steps on base (a Part shape). Returns the new solid."""
    import FreeCAD as App
    import Part
    shape = base.copy()
    size = 10.0 * max(base.BoundBox.DiagonalLength, 1.0)
    moved = None
    for st in steps:
        op = st[0]
        if op == "cut":
            shape = shape.cut(_box(*st[1:]))
        elif op == "box":
            shape = shape.fuse(_box(*st[1:]))
        elif op == "bend":
            shape = shape.fuse(_sector(*st[1:]))
        elif op == "keep":
            T, s = st[1], st[2]
            shape = shape.common(_halfspace(T, s, size, keep_below=True))
        elif op == "move":
            T, s, BA, M = st[1:]
            src = base.common(_halfspace(add(T, mul(unit(s), BA)), s, size, keep_below=False))
            o, X, Y, Z = M
            m = App.Matrix(X[0], Y[0], Z[0], o[0], X[1], Y[1], Z[1], o[1], X[2], Y[2], Z[2], o[2], 0, 0, 0, 1)
            moved = src.copy()
            moved.transformShape(m, True)
            shape = shape.fuse(moved)
        elif op == "prism":
            poly, u, w = st[1], st[2], st[3]
            face = Part.Face(Part.makePolygon([_V(p) for p in poly + poly[:1]]))
            shape = shape.fuse(face.extrude(_V(mul(u, w))))
        else:
            raise ValueError("step %r" % (op,))
    shape = shape.removeSplitter()
    solids = shape.Solids
    if not solids:
        raise ValueError("no solid left")
    return solids[0] if len(solids) == 1 else Part.makeCompound(solids)


# ---------------------------------------------------------------- finding the edge on the shape
def edge_frame(shape, p0, p1, thickness, tol=1e-3):
    """{"E0", "E1", "n", "s"} for the sheet edge with these end points: n is the outward normal of the big face
    beside it, s the outward normal of the side face (the one about one thickness wide)."""
    import Part
    best = None
    for e in shape.Edges:
        if len(e.Vertexes) != 2:
            continue
        a, b = (tuple(v.Point) for v in e.Vertexes)
        if norm(sub(a, p0)) < tol and norm(sub(b, p1)) < tol:
            best = (e, a, b)
        elif norm(sub(a, p1)) < tol and norm(sub(b, p0)) < tol:
            best = (e, b, a)
        if best:
            break
    if best is None:
        raise ValueError("the flange's edge is not on the shape")
    edge, E0, E1 = best
    u = unit(sub(E1, E0))
    big = side = None
    for fc in shape.ancestorsOfType(edge, Part.Face):
        if not isinstance(fc.Surface, Part.Plane):
            continue
        umid = fc.ParameterRange
        nrm = tuple(fc.normalAt((umid[0] + umid[1]) / 2, (umid[2] + umid[3]) / 2))
        across = unit(cross(nrm, u))
        reach = max(abs(dot(sub(tuple(v.Point), E0), across)) for v in fc.Vertexes)
        if abs(reach - thickness) < max(tol, 1e-3 * thickness):
            side = nrm
        else:
            big = nrm
    if big is None or side is None:
        raise ValueError("the edge is not between a sheet face and a side face one thickness wide")
    return {"E0": E0, "E1": E1, "n": big, "s": side}


class SheetMetalFeature:
    """A SOLIDWORKS sheet metal feature after the Base Flange (see the module text). Its values are
    properties; the shape is the plan built on BaseFeature."""

    def __init__(self, feature, kind, row, sheet):
        import json
        feature.addProperty("App::PropertyString", "SheetMetalKind", "Sheet metal", "SOLIDWORKS feature type")
        feature.addProperty("App::PropertyString", "Values", "Sheet metal", "The feature's values (JSON)")
        feature.addProperty("App::PropertyFloat", "FwSheetThickness", "Sheet metal", "Sheet thickness (mm)")
        feature.addProperty("App::PropertyFloat", "FwBendRadius", "Sheet metal", "Default bend radius (mm)")
        feature.addProperty("App::PropertyFloat", "FwKFactor", "Sheet metal", "K-factor")
        feature.SheetMetalKind = kind
        feature.Values = json.dumps({k: v for k, v in row.items() if k not in ("dimensions", "sketch")},
                                    sort_keys=True, default=str)
        feature.FwSheetThickness = float(sheet["thickness"])
        feature.FwBendRadius = float(sheet["radius"])
        feature.FwKFactor = float(sheet.get("k_factor", 0.5))
        feature.Proxy = self

    def execute(self, feature):
        import json
        row = json.loads(feature.Values)
        sheet = {"thickness": feature.FwSheetThickness, "radius": feature.FwBendRadius,
                 "k_factor": feature.FwKFactor}
        base = feature.BaseFeature.Shape
        feature.Shape = build(plan_on_shape(feature.SheetMetalKind, row, sheet, base), base)

    def dumps(self):
        return None

    def loads(self, _state):
        pass


def plan_on_shape(kind, row, sheet, base):
    """The plan's steps for row on the shape base (finds the edge, or the bend line's extents)."""
    if kind in ("sm_edge_flange", "sm_hem", "sm_miter_flange"):
        p0, p1 = (tuple(map(float, p)) for p in row["edge_mm"])
        if kind == "sm_miter_flange":
            geom = {"E0": p0, "E1": p1}
        else:
            geom = edge_frame(base, p0, p1, float(sheet["thickness"]))
        return PLANS[kind](row, geom, sheet)[0]
    if kind == "sm_sketched_bend":
        L0, L1 = (tuple(map(float, p)) for p in row["line_mm"])
        u = unit(sub(L1, L0))
        n = tuple(map(float, row["face_normal"]))
        fixed = tuple(map(float, row["fixed_point_mm"]))
        away = sub(L0, fixed)
        s = unit(sub(away, add(mul(u, dot(away, u)), mul(n, dot(away, n)))))
        along = [dot(sub(tuple(v.Point), L0), u) for v in base.Vertexes]
        beyond = max(dot(sub(tuple(v.Point), L0), s) for v in base.Vertexes)
        geom = {"L0": L0, "L1": L1, "n": n, "fixed": fixed, "u_range": (min(along), max(along)), "beyond": beyond}
        return plan_sketched_bend(row, geom, sheet)[0]
    raise ValueError("sheet metal kind %r" % (kind,))
