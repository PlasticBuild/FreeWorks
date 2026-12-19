# SPDX-License-Identifier: LGPL-2.1-or-later
"""Full-round fillets from SOLIDWORKS parts (post-release, switch FullRoundFillet, off by default).

A SOLIDWORKS fillet of radius R on both outline loops of a pad exactly 2R thick makes a full round: the pad's side
faces vanish (CrutchPart1 Fillet1, R15 on a 30 mm slab). OpenCASCADE cannot build that at exactly R, and the reader's
eased radius leaves a sliver face (zero area, 0.18 mm edge tolerance); every later boolean against the stored body then
comes back empty, so the score is meaningless and the fillets after it cannot be placed.

Here the full round is built exactly, from the pad's own profile:
  the profile offset inward by R, extruded 2R  +  a disk of radius R swept round that offset outline at mid-height
  (cylinders along its lines, tori along its arcs, spheres only at corners that are not tangent),
then the subtractive features between the pad and the fillet are cut again (SOLIDWORKS rounds the rims as if the
later cuts were not there: the rounds run on under them, 12-10 rule A). Edges the stored body rounds with R that
makeFillet still refuses, between two faces both extruded along the edge (a plane and a cylinder along it), are
blended exactly by cutting their 2D corner region (rule B; CrutchPart1's arch corners E13/E15, centre +-54.314, 15).

The result is a PartDesign::FeaturePython ("Fillet1") that recomputes from the pad and the features before it, kept
only when it scores better against the stored body than the eased fillet.

Switch: Mod/FreeWorks/SolidWorksFiles FullRoundFillet (default False); env FW_FULL_ROUND=1/0 wins.
"""
import math
import os

import FreeCAD as App

PARAMS = "User parameter:BaseApp/Preferences/Mod/FreeWorks/SolidWorksFiles"
_SUB_TYPES = ("PartDesign::Pocket", "PartDesign::Hole", "PartDesign::Groove")
_TOL = 1e-6


def enabled():
    env = os.environ.get("FW_FULL_ROUND")
    if env in ("0", "1"):
        return env == "1"
    try:
        return App.ParamGet(PARAMS).GetBool("FullRoundFillet", False)
    except Exception:
        return False


def _log(where, err):
    try:
        App.Console.PrintLog("fullround %s: %s\n" % (where, err))
    except Exception:
        pass


# geometry -----------------------------------------------------------------------------------------------------

def _profile_face(pad):
    import Part
    prof = pad.Profile[0] if isinstance(pad.Profile, tuple) else pad.Profile
    if prof is None:
        return None
    sh = prof.Shape
    wires = sh.Wires
    if len(wires) != 1 or not wires[0].isClosed():
        return None     # one outline only: a pad with islands or several loops is left to the old way
    # the sketch's edges sorted afresh (as the proven prototype): the outline's start and direction set where the
    # rim surfaces put their seams, and with the sketch wire's own order CrutchPart1's later R3 seam fillet
    # (Fillet3) fails in OCC; with this order it builds (0.002 %)
    try:
        face = Part.Face(Part.Wire(Part.__sortEdges__(sh.Edges)))
    except Exception:
        face = Part.Face(wires[0])
    return face if face.isValid() else None


def _side(pad, face, R):
    """Unit vector from the profile plane into the pad, or None when the pad is not a one-sided slab 2R thick that
    starts on its profile plane."""
    n = face.normalAt(0, 0)
    sh = pad.Shape
    c = face.CenterOfMass
    for s in (1, -1):
        d = n * s
        if sh.isInside(c + d * R, 1e-7, True) and not sh.isInside(c - d * R, 1e-7, True):
            span = [p.dot(d) for p in (v.Point for v in sh.Vertexes)]
            base = c.dot(d)
            if span and abs(min(span) - base) < 1e-6 and abs(max(span) - base - 2 * R) < 1e-6:
                return d
    return None


def _on_outline(edge, wires, tol=1e-5):
    import Part
    try:
        a, b = edge.ParameterRange
        pts = [edge.valueAt(a + (b - a) * t) for t in (0.1, 0.5, 0.9)]
        return any(all(w.distToShape(Part.Vertex(p))[0] < tol for p in pts) for w in wires)
    except Exception:
        return False


def full_round_slab(face, d, R):
    """The exact full round of the slab face x [0, 2R] along d."""
    import Part
    inner = face.makeOffset2D(-R, 0)    # arc joins: the offset of a rounded outline stays tangent
    if inner.ShapeType != "Face":
        if not inner.Faces:
            return None
        inner = inner.Faces[0]
    if len(inner.Wires) != 1:
        return None
    core = inner.extrude(d * (2 * R))
    path = inner.OuterWire.copy()
    path.translate(d * R)
    parts = []
    for e in path.Edges:    # the wire's own edge order and orientation, as the proven prototype (seams land inside)
        p0 = e.valueAt(e.FirstParameter)
        # the disk's circle starts on the slab's top tangent line (+d): every tube seam then lies on an edge the
        # rim has anyway. A seam left to the default (it follows the edge direction) can land on the outer rim,
        # where it splits the rim and the later seam fillets fail (CrutchPart1 Fillet3, sketch wire order)
        circ = Part.Circle(p0, e.tangentAt(e.FirstParameter), R)
        circ.XAxis = d
        disk = Part.Face(Part.Wire(circ.toShape()))
        if isinstance(e.Curve, Part.Line):
            parts.append(disk.extrude(e.valueAt(e.LastParameter) - p0))
        elif isinstance(e.Curve, Part.Circle):
            ang = math.degrees(e.LastParameter - e.FirstParameter)
            c = e.Curve.Location if hasattr(e.Curve, "Location") else e.Curve.Center
            pe = e.valueAt(e.LastParameter)
            got = None
            for s in (1, -1):
                r = disk.revolve(c, e.Curve.Axis, s * ang)
                if any((f.CenterOfMass - pe).Length < 1e-6 for f in r.Faces if isinstance(f.Surface, Part.Plane)):
                    got = r
                    break
            if got is None:
                return None
            parts.append(got)
        else:
            return None     # spline outlines: not handled
    for v in path.Vertexes:
        # a ball only where the outline kinks; tangents are compared as lines (edge orientation may differ)
        at = [e for e in path.Edges if any((w.Point - v.Point).Length < 1e-7 for w in e.Vertexes)]
        if len(at) != 2:
            continue
        t = [e.tangentAt(e.parameterAt(v)) for e in at]
        a = t[0].getAngle(t[1])
        if min(a, math.pi - a) > 1e-6:
            parts.append(Part.makeSphere(R, v.Point))
    # the tube first, then the core (the order the proven prototype used): fusing all at once left a cylinder
    # seam vertex on the rim circle, and the later R3 seam fillets (CrutchPart1 Fillet3) failed against it
    tube = parts[0].multiFuse(parts[1:]).removeSplitter() if len(parts) > 1 else parts[0]
    sol = core.fuse(tube).removeSplitter()
    sol = sol.Solids[0] if len(sol.Solids) == 1 else None
    return sol if sol is not None and sol.isValid() else None


def _extruded_along(face, d):
    import Part
    s = face.Surface
    if isinstance(s, Part.Plane):
        return abs(s.Axis.dot(d)) < 1e-9
    if isinstance(s, Part.Cylinder):
        return abs(abs(s.Axis.dot(d)) - 1) < 1e-9
    return False


def corner_blend(shape, edge, R):
    """Rule B: cut the 2D corner region of a sharp straight edge between two faces extruded along it. None if the
    edge is not of that kind or the 2D fillet does not exist."""
    import Part
    try:
        import DraftGeomUtils
    except Exception as err:
        _log("draft", err)
        return None
    if not isinstance(edge.Curve, Part.Line):
        return None
    d = edge.Vertexes[-1].Point - edge.Vertexes[0].Point
    if d.Length < _TOL:
        return None
    d.normalize()
    faces = shape.ancestorsOfType(edge, Part.Face)
    if len(faces) != 2 or not all(_extruded_along(f, d) for f in faces):
        return None
    mid = edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2)
    sec = shape.slice(d, mid.dot(d))
    ed = [x for w in sec for x in w.Edges if any((v.Point - mid).Length < 1e-5 for v in x.Vertexes)]
    if len(ed) != 2:
        return None
    fl = DraftGeomUtils.fillet(ed, R)
    if not fl or len(fl) != 3:
        return None
    arc = fl[1]
    pieces = []
    for t in (arc.Vertexes[0].Point, arc.Vertexes[-1].Point):
        own = min(ed, key=lambda x: x.distToShape(Part.Vertex(t))[0])
        c = own.Curve
        pieces.append(c.toShape(*sorted((c.parameter(t), c.parameter(mid)))))
    try:
        region = Part.Face(Part.Wire(Part.__sortEdges__([pieces[0], arc, pieces[1]])))
    except Exception:
        return None
    ext = shape.BoundBox.DiagonalLength
    region.translate(d * (-ext))
    out = shape.cut(region.extrude(d * (2 * ext))).removeSplitter()
    out = out.Solids[0] if len(out.Solids) == 1 else None
    return out if out is not None and out.isValid() else None


# the feature ---------------------------------------------------------------------------------------------------

def _history(base, pad):
    """Features from just after pad up to base (inclusive), oldest first; None if pad is not in base's history."""
    out, o, n = [], base, 0
    while o is not None and o != pad and n < 500:
        out.append(o)
        o, n = getattr(o, "BaseFeature", None), n + 1
    return list(reversed(out)) if o == pad else None


def build(pad, base, R, corners=()):
    """The full-round shape: pad rounded, the subtractive features after it (up to base) cut again, the corner
    blends at the given (point, direction) pairs. None when anything does not fit."""
    face = _profile_face(pad)
    if face is None or getattr(pad, "BaseFeature", None) is not None:
        return None
    d = _side(pad, face, R)
    if d is None:
        return None
    hist = _history(base, pad)
    if hist is None or any(o.TypeId not in _SUB_TYPES for o in hist):
        return None
    shape = full_round_slab(face, d, R)
    if shape is None:
        return None
    prev = pad.Shape
    for o in hist:
        tool = prev.cut(o.Shape)
        prev = o.Shape
        if tool.Volume > _TOL:
            shape = shape.cut(tool).removeSplitter()
            if len(shape.Solids) != 1:
                return None
            shape = shape.Solids[0]
    for p, dv in corners:
        hit = [e for e in shape.Edges if e.distToShape(_vertex(p))[0] < 1e-5
               and isinstance(e.Curve, _line()) and abs(abs(e.Curve.Direction.dot(dv)) - 1) < 1e-9]
        if len(hit) != 1:
            return None
        nxt = corner_blend(shape, hit[0], R)
        if nxt is None:
            return None
        shape = nxt
    return shape if shape.isValid() else None


def why_not(obj):
    """(fullround r2, review N2) The recompute error in plain words, with what to do."""
    R = obj.Radius.Value if hasattr(obj.Radius, "Value") else float(obj.Radius)
    pad = obj.Pad
    fix = (" Undo the change, or delete %s and add an ordinary fillet." % obj.Label)
    try:
        face = _profile_face(pad)
        if face is None:
            return ("Full round %s: %s's sketch is no longer one closed outline." % (obj.Label, pad.Label)) + fix
        if getattr(pad, "BaseFeature", None) is not None:
            return ("Full round %s: %s is no longer the first solid feature." % (obj.Label, pad.Label)) + fix
        if _side(pad, face, R) is None:
            zs = [v.Point.dot(face.normalAt(0, 0)) for v in pad.Shape.Vertexes]
            thick = (max(zs) - min(zs)) if zs else 0.0
            return ("Full round %s: a full round of R%g needs %s to be one-sided and exactly %g mm thick (now %g mm)."
                    % (obj.Label, R, pad.Label, 2 * R, round(thick, 4))) + fix
        hist = _history(obj.BaseFeature, pad)
        if hist is None or any(o.TypeId not in _SUB_TYPES for o in hist):
            return ("Full round %s: only cuts (pocket, hole, groove) may come between %s and it."
                    % (obj.Label, pad.Label)) + fix
    except Exception:
        pass
    return ("Full round %s: the cuts after %s or its corner blends no longer fit the part." % (obj.Label, pad.Label)) + fix


def _vertex(p):
    import Part
    return Part.Vertex(p)


def _line():
    import Part
    return Part.Line


class FullRound:
    """PartDesign::FeaturePython proxy: recomputes the full round from the pad and the features before it."""

    def execute(self, obj):
        sh = build(obj.Pad, obj.BaseFeature, obj.Radius.Value if hasattr(obj.Radius, "Value") else obj.Radius,
                   list(zip(obj.CornerPoints, obj.CornerDirections)))
        if sh is None:
            raise RuntimeError(why_not(obj))
        obj.Shape = sh

    def dumps(self):
        return None

    def loads(self, state):
        pass


def make(body, label, pad, R, corners=()):
    obj = body.newObject("PartDesign::FeaturePython", "Fillet")
    obj.addProperty("App::PropertyLink", "Pad", "Full round", "The pad 2R thick whose outlines are rounded")
    obj.addProperty("App::PropertyLength", "Radius", "Full round", "Fillet radius (half the pad's thickness)")
    obj.addProperty("App::PropertyVectorList", "CornerPoints", "Full round", "Points on the corner edges blended in 2D")
    obj.addProperty("App::PropertyVectorList", "CornerDirections", "Full round", "Directions of those corner edges")
    obj.Pad = pad
    obj.Radius = R
    obj.CornerPoints = [p for p, _ in corners]
    obj.CornerDirections = [d for _, d in corners]
    obj.Label = label
    obj.Proxy = FullRound()
    return obj


# the reader's hook ---------------------------------------------------------------------------------------------

def is_full_round(obj):
    return isinstance(getattr(obj, "Proxy", None), FullRound)


def try_full_round(rb, f, base, edges, eased):
    """Called by ApiRebuilder._api_dressup once the eased fillet that leaves a sliver is built (r2, review F1: it is
    what the full round has to beat). Always returns a live feature to use as the dress-up: the new full round
    (eased one removed), or the eased one (untouched, or rebuilt the same way if it had to be removed).
    is_full_round(result) tells which."""
    if not enabled():
        return eased
    try:
        return _try(rb, f, base, edges, eased)
    except Exception as err:
        _log("try", err)
        return eased


def _try(rb, f, base, edges, eased):
    R = float(f.get("radius") or 0)
    if R <= 0 or base is None:
        return eased
    pad = None
    o, n = getattr(base, "BaseFeature", None), 0
    cand = [base]
    while o is not None and n < 500:
        cand.append(o)
        o, n = getattr(o, "BaseFeature", None), n + 1
    for o in cand:
        if o.TypeId == "PartDesign::Pad":
            pad = o
            break
    if pad is None:
        return eased
    face = _profile_face(pad)
    if face is None:
        return eased
    d = _side(pad, face, R)
    if d is None:
        return eased
    w0 = face.OuterWire
    w1 = w0.copy()
    w1.translate(d * (2 * R))
    bsh = base.Shape
    if not edges or not all(_on_outline(bsh.getElement(e), (w0, w1)) for e in edges):
        return eased
    shape = build(pad, base, R)
    if shape is None:
        return eased
    corners = []
    # edges the stored body rounds with R that are still sharp: corner blends where makeFillet refuses them
    try:
        from .rebuild_api import fillet_signature
        sig = fillet_signature(shape, rb.ref, R) or []
    except Exception as err:
        _log("signature", err)
        sig = []
    marks = []
    for name in sig:
        try:
            e = shape.getElement(name)
            dv = e.Vertexes[-1].Point - e.Vertexes[0].Point
            if isinstance(e.Curve, _line()) and dv.Length > _TOL:
                dv.normalize()
                marks.append((e.valueAt((e.FirstParameter + e.LastParameter) / 2), dv))
        except Exception:
            continue
    for p, dv in marks:
        # found again on the current shape: names change after each blend
        hit = [e for e in shape.Edges if e.distToShape(_vertex(p))[0] < 1e-5
               and isinstance(e.Curve, _line()) and abs(abs(e.Curve.Direction.dot(dv)) - 1) < 1e-9]
        if len(hit) != 1:
            continue
        e = hit[0]
        try:
            shape.makeFillet(R, [e])
            continue        # makeFillet can do it: not this module's job
        except Exception:
            pass
        nxt = corner_blend(shape, e, R)
        if nxt is not None and rb.mismatch(nxt) <= rb.mismatch(shape):
            corners.append((p, dv))
            shape = nxt
    err_new = rb.mismatch(shape)
    err_old = rb.mismatch(eased.Shape) if eased is not None and not eased.Shape.isNull() else float("inf")
    if not err_new < err_old:
        return eased
    if build(pad, base, R, corners) is None:     # what execute will do, checked before the document changes
        return eased
    keep = (tuple(eased.Base[1]) if eased.Base else tuple(edges), float(eased.Radius.Value))

    def back():
        b = rb.body.newObject("PartDesign::Fillet", "Feature")     # the eased fillet as it was
        b.Label = f["name"]
        b.Base = (base, list(keep[0]))
        b.Radius = keep[1]
        b.Refine = True
        rb.recompute_ok(b)
        return b
    rb._remove(eased)
    obj = None
    try:            # review F2: from here on the eased fillet is gone, so any failure rebuilds it
        obj = make(rb.body, f["name"], pad, R, corners)
        good = rb.recompute_ok(obj) and obj.Shape.isValid()
    except Exception as err:
        _log("make", err)
        good = False
    if not good:
        if obj is not None:
            try:
                rb._remove(obj)
            except Exception:
                pass
        return back()
    rb.note(f["name"], "full round", kind="fillet", radius=R, pad=pad.Label, corner_blends=len(corners),
            mismatch=rb.pct(rb.mismatch(obj.Shape)), eased_mismatch=rb.pct(err_old))
    return obj
