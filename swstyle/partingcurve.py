# SPDX-License-Identifier: LGPL-2.1-or-later
"""partingcurve-050: Parting Line draft along a curved parting line that climbs.

SolidWorks' Draft > Parting Line keeps the parting line where it is and leans the faces on the pull
side away from it by the draft angle, whatever the line's shape: on a round part split by a sloping
plane (an ellipse round it), the wall above the split is drafted from the ellipse up. FreeWorks'
parting line draft (partingdraft.parting_draft) took curved parting lines only when they were level
(square to the direction of pull) and refused the rest: "A curved parting line has to be level...".

With this on, a curved parting line that climbs is drafted when it goes all the way round a wall (a
face that runs with the pull along the line: a cylinder, an extruded outline). r2: so is a curved
LEVEL line that goes all the way round a wall: partingdraft turns flat faces only, and on a round
wall it left the wall as it was (the draft did nothing, with no message). Each point of the
wall above the line moves in by its height over the line times tan(angle): the new wall is the
ruled surface from the parting line leaning in by the draft angle. The other parting edges of the
same feature (straight ones, level ones) go through partingdraft as before, first.
Direction 2 (the other side drafted the other way) and Step Draft are left as they were.

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/PartingCurveDraft (bool; read at start-up).
partingdraft.py is not edited: parting_draft is wrapped at start-up (the feature's execute looks it up at each call).
"""
import math

import FreeCAD as App

PARAM = "PartingCurveDraft"
SAMPLES = 240
ORIGINAL = {}
V = App.Vector


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


# --------------------------------------------------------------------------- plain math
def lean(d, n, angle):
    """The drafted wall's direction at a point of the parting line: up the pull d, leaning in (against the wall's
    outward normal n, square to d) by angle degrees, per unit of height."""
    t = math.tan(math.radians(angle))
    return (d[0] - n[0] * t, d[1] - n[1] * t, d[2] - n[2] * t)


def climbs(heights, tol=1e-6):
    """True when a parting edge's sampled heights along the pull are not all the same."""
    return max(heights) - min(heights) > tol


def removed_volume_cylinder(r, top, h_of, angle, n=2000):
    """Exact volume a Parting Line draft takes off a cylinder of radius r (axis along the pull) cut flat at height
    top, parted along h_of(theta), drafted by angle: per unit angle, int_0^H (r - s) s' ds with s = z tan(a)."""
    t = math.tan(math.radians(angle))
    total = 0.0
    for i in range(n):
        th = 2 * math.pi * (i + 0.5) / n
        H = top - h_of(th)
        total += r * t * H * H / 2.0 - t * t * H ** 3 / 6.0
    return total * 2 * math.pi / n


# --------------------------------------------------------------------------- the part
def _heights(edge, d):
    return [edge.valueAt(edge.FirstParameter + (edge.LastParameter - edge.FirstParameter) * k / 8.0).dot(d)
            for k in range(9)]


def curved_climbing(edge, d):
    from . import partingdraft
    return partingdraft._edge_line(edge) is None and climbs(_heights(edge, d))


def _bspline(points):
    import Part
    c = Part.BSplineCurve()
    c.interpolate(points, PeriodicFlag=True)
    return c.toShape()


def draft_wall(solid, face, edges, d, angle):
    """solid with the wall face drafted by angle from the closed parting line (edges) up the pull d."""
    import Part
    wire = Part.Wire(Part.__sortEdges__(list(edges)))
    if not wire.isClosed():
        raise RuntimeError("A curved parting line that climbs has to go all the way round the face for now.")
    pts = wire.discretize(Number=SAMPLES + 1)[:-1]
    reach = solid.BoundBox.DiagonalLength * 2.0 + 10.0
    low = min(p.dot(d) for p in pts)
    up = max(v.Point.dot(d) for v in solid.Vertexes) if solid.Vertexes else low + reach
    height = (up - low) + reach * 0.25
    bottom, top, bottom_out, top_out = [], [], [], []
    for p in pts:
        u, v = face.Surface.parameter(p)
        n = face.normalAt(u, v)
        if abs(n.dot(d)) > 1e-6:
            raise RuntimeError("A curved parting line that climbs needs the face above it to run with the pull "
                               "(a wall) for now.")
        n = n - d * n.dot(d)
        n.normalize()
        w = V(*lean((d.x, d.y, d.z), (n.x, n.y, n.z), angle))
        q = p + w * (height - (p.dot(d) - low))         # every top point at the same height
        bottom.append(p)
        top.append(q)
        bottom_out.append(p + n * reach)
        top_out.append(q + n * reach)
    eb, et, ebo, eto = (_bspline(x) for x in (bottom, top, bottom_out, top_out))
    faces = [Part.makeRuledSurface(eb, et), Part.makeRuledSurface(ebo, eto),
             Part.makeRuledSurface(eb, ebo), Part.makeRuledSurface(et, eto)]
    shell = Part.Shell(faces)
    shell.sewShape()
    tool = Part.Solid(shell)
    if tool.Volume < 0:
        tool.reverse()
    if not tool.isValid() or tool.Volume <= 1e-9:
        raise RuntimeError("The draft could not be made.")
    out = solid.cut(tool)
    try:
        out = out.removeSplitter()
    except Exception:
        pass
    if out.isNull() or not out.isValid() or not out.Solids:
        raise RuntimeError("The draft could not be made.")
    return out.Solids[0] if len(out.Solids) == 1 else out


def _closed(edges):
    """True when the edges make one closed loop."""
    try:
        import Part
        return Part.Wire(Part.__sortEdges__(list(edges))).isClosed()
    except Exception:
        return False


def parting_draft(solid, edges, pull_point, d, angle, mode, others=(), tangent=False,
                  steps="Tapered steps", angle2=None, reduced=False):
    original = ORIGINAL["parting_draft"]
    if mode == "Step Draft" or angle2 is not None:
        return original(solid, edges, pull_point, d, angle, mode, others, tangent, steps, angle2, reduced)
    from . import partingdraft
    groups = []                 # [face, [edges]]: the curved parting edges, by the wall they draft
    for e in edges:
        if partingdraft._edge_line(e) is not None:
            continue
        other = any(e.isSame(o) for o in others)
        f = partingdraft.drafted_face(solid, e, d, other)
        if f is None:
            continue
        g = next((g for g in groups if g[0].isSame(f)), None)
        if g is None:
            groups.append([f, [e]])
        else:
            g[1].append(e)
    # ours: a wall whose curved line climbs (partingdraft refuses it), or goes all the way round level (partingdraft
    # turns flat faces only: on a round wall it left the wall as it was, drafting nothing)
    groups = [g for g in groups if any(curved_climbing(e, d) for e in g[1]) or _closed(g[1])]
    if not groups:
        return original(solid, edges, pull_point, d, angle, mode, others, tangent, steps, angle2, reduced)
    mine = [e for g in groups for e in g[1]]
    rest = [e for e in edges if not any(e.isSame(m) for m in mine)]
    out = solid
    if rest:
        rest_others = [o for o in others if any(o.isSame(e) for e in rest)]
        out = original(solid, rest, pull_point, d, angle, mode, rest_others, tangent, steps, None, reduced)
    for face, edges_here in groups:
        live_face = next((f for f in out.Faces if partingdraft._same_face(face, f)), None)
        live_edges = [next((g for g in out.Edges if partingdraft._same_edge(e, g)), None) for e in edges_here]
        if live_face is None or any(e is None for e in live_edges):
            raise RuntimeError("The draft could not be made: a parting edge was changed by the other edges' drafts.")
        tries = [angle] + ([angle / 2.0, angle / 4.0, angle / 8.0] if reduced else [])
        last = None
        for a in tries:
            try:
                out = draft_wall(out, live_face, live_edges, d, a)
                last = None
                break
            except Exception as err:
                last = err
        if last is not None:
            raise last
    return out


def install():
    """Wrap partingdraft.parting_draft; True when on."""
    if not enabled():
        return False
    from . import partingdraft
    if partingdraft.parting_draft is not parting_draft:
        ORIGINAL.setdefault("parting_draft", partingdraft.parting_draft)
        partingdraft.parting_draft = parting_draft
    return True
