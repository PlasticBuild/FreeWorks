# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Setback Parameters (Fillet): at a corner where three or more filleted edges
meet, the fillets stop a setback distance from the corner along each edge, and a smooth blend
patch joins them there instead of FreeCAD's own corner.

FreeCAD's Fillet has no setbacks, so this is a PartDesign::FeaturePython of its own (same tree
place, icon and page as Fillet1):

1. the edges are filleted as FreeCAD does (one radius, or one per item: Multi Radius Fillet),
2. at every setback vertex the corner is cut away by one plane per edge, square to the edge, at
   that edge's setback distance from the vertex,
3. the hole is closed by a surface tangent (G1) to every face round it (FreeCAD's Surface
   Filling, made in the hidden scratch document), and sewn into the solid.

Setback distances must be larger than the fillet radius. The blend is a rough match of
SolidWorks' setback corner: same stops along the edges, same tangency, its own curvature.

It also makes SolidWorks' Round corners (Fillet Options): where two picked edges meet at a
corner and FreeCAD's fillets meet in a sharp mitre, that corner is cut back one and a half
radii along every edge there and blended the same way, so the fillets run round it.

FilletXpert's Corner tab (filletxpert.py) uses it too: a corner's alternatives are the corner
made with one of its edges filleted before the others (OpenCascade blends the rest over it,
another shape each time) or run round (the blend above); CornerFirst keeps the choice.

The same feature makes SolidWorks' Keep features off (Fillet Options): the features (bosses,
cuts, holes) a fillet would run over, inside its radius of the picked edges, are taken out of
the part first (OpenCascade's defeaturing), and the fillet rolls over where they were.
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

import math

import FreeCAD as App

from . import bodynames
from .facemerge import tidy

TYPE = "PartDesign::FeaturePython"
PARTIAL_CONDITIONS = ("None", "Distance", "Percentage", "Reference")   # features-481: SW's Reference Offset
ICON = "FEATURES_FILLET"
SEP = "/"


def is_setback_fillet(obj):
    try:
        return obj.TypeId == TYPE and isinstance(obj.Proxy, SetbackFilletFeature)
    except Exception:
        return False


def vertex_edges(shape, vertex):
    """The edges of shape that end at vertex (seams and degenerate edges left out)."""
    from .vertexchamfer import incident_edges
    return [e for e in incident_edges(shape, vertex) if e.Length > 1e-9 and not e.isClosed()]


def _away(edge, vertex):
    """Unit direction along the edge, away from the vertex (its chord, for a curved edge)."""
    a = edge.valueAt(edge.FirstParameter)
    b = edge.valueAt(edge.LastParameter)
    d = (b - a) if (a - vertex.Point).Length < (b - vertex.Point).Length else (a - b)
    d.normalize()
    return d


def _same(a, b):
    if a.isSame(b):
        return True
    try:
        return abs(a.Length - b.Length) < 1e-7 and (a.CenterOfMass - b.CenterOfMass).Length < 1e-7
    except Exception:
        return False


def _corner_region(vertex, dirs, dists):
    """The solid near vertex on its side of every setback plane."""
    import Part
    V = App.Vector
    v = vertex.Point
    size = 4.0 * max(dists)
    region = Part.makeBox(size, size, size, v - V(size / 2.0, size / 2.0, size / 2.0))
    for d, s in zip(dirs, dists):
        plane = Part.makePlane(4 * size, 4 * size, V(0, 0, 0), d)
        plane.translate(v + d * s - plane.CenterOfMass)
        region = region.cut(plane.extrude(d * size))
    return region


def _patch(keep, edges):
    """A face over the closed loop of edges, tangent to the kept faces along each of them."""
    import Part
    from . import multiradius
    scratch = multiradius._scratch_doc()
    holder = multiradius._add_preview(scratch, "Part::Feature", "SetbackKeep")
    fill = None
    try:
        holder.Shape = Part.Compound(keep)
        shape = holder.Shape
        e_names, f_names = [], []
        for e in edges:
            i = next((i for i, g in enumerate(shape.Edges, 1) if _same(g, e)), None)
            k = next((k for k, f in enumerate(shape.Faces, 1) if any(_same(g, e) for g in f.Edges)), None)
            if i is None or k is None:
                raise RuntimeError("The setback corner could not be closed.")
            e_names.append("Edge%d" % i)
            f_names.append("Face%d" % k)
        fill = multiradius._add_preview(scratch, "Surface::Filling", "SetbackPatch")
        fill.BoundaryEdges = [(holder, n) for n in e_names]
        fill.BoundaryFaces = f_names
        fill.BoundaryOrder = [1] * len(e_names)      # G1: tangent to every face round it
        multiradius._require_preview(scratch)
        scratch.recompute()
        multiradius._require_preview(scratch)
        out = fill.Shape.copy()
        if out.isNull() or not out.Faces:
            raise RuntimeError("The setback corner could not be blended.")
        return out.Faces[0]
    finally:
        for obj in (fill, holder):
            if obj is not None:
                try:
                    multiradius._remove_preview(scratch, obj)
                except Exception as _fw_err:
                    _fw_log("setbackfillet.py:127", _fw_err)
        multiradius._not_modified(scratch)


def setback_corner(solid, vertex, dirs, dists):
    """solid (already filleted) with the corner at vertex cut back and blended."""
    import Part
    region = _corner_region(vertex, dirs, dists)
    cut = solid.cut(region)
    if len(cut.Solids) == 1:
        cut = cut.Solids[0]
    planes = [(vertex.Point + d * s, d) for d, s in zip(dirs, dists)]

    def on_plane(f):
        if f.Surface.__class__.__name__ != "Plane":
            return False
        try:
            n = f.normalAt(*f.Surface.parameter(f.CenterOfMass))
        except Exception:
            return False
        return any(abs((f.CenterOfMass - p).dot(d)) < 1e-6 and abs(abs(n.dot(d)) - 1) < 1e-6
                   for p, d in planes)

    cap = [f for f in cut.Faces if on_plane(f)]
    keep = [f for f in cut.Faces if not any(f.isSame(c) for c in cap)]
    if not cap:
        raise RuntimeError("The setback corner could not be made: try other distances.")
    loop = []
    for f in cap:
        for e in f.Edges:
            if any(any(e.isSame(g) for g in k.Edges) for k in keep) and not any(e.isSame(x) for x in loop):
                loop.append(e)
    try:
        loop = Part.__sortEdges__(loop)     # Surface Filling takes its edges end to end
        closed = Part.Wire(loop).isClosed()
    except Exception:
        closed = False
    if not closed:
        raise RuntimeError("The setback corner could not be made: try other distances.")
    patch = _patch(keep, loop)
    shell = Part.Shell(keep + [patch])
    from . import sewtol
    shell = sewtol.sew(shell)
    from . import safesolid
    out = safesolid.solid(Part.Shell(shell.Faces))
    try:
        out.fix(1e-7, 1e-7, 1e-7)
    except Exception as _fw_err:
        _fw_log("setbackfillet.py:173", _fw_err)
    if out.Volume < 0:
        out.reverse()
    if out.isNull() or not out.isValid() or out.Volume <= 0:
        raise RuntimeError("The setback corner could not be made: try other distances.")
    return out


def round_corner(solid, base, vertex, r):
    """solid (base filleted by r on two edges that meet at vertex) with the mitre between the two fillets
    rounded, or None where this construction does not apply: a flat face with a flat side along each of its
    two straight edges, both sides at the same angle to it.

    At each height the mitre's sharp corner becomes an arc that grows from nothing at the foot, where the
    side edge stays sharp, to its largest at the top face. The blend is tangent to both fillets and to the
    top face: an outside corner only loses material, an inside one only gains it (the filled patch used
    before bulged out past the part)."""
    import Part
    edges = vertex_edges(base, vertex)
    if len(edges) != 3 or any(e.Curve.TypeId not in ("Part::GeomLine", "Part::GeomLineSegment") for e in edges):
        return None
    faces = [base.ancestorsOfType(e, Part.Face) for e in edges]
    if any(len(fs) != 2 or any(f.Surface.TypeId != "Part::GeomPlane" for f in fs) for fs in faces):
        return None
    v = vertex.Point
    dirs = [_away(e, vertex) for e in edges]

    def out_of(face):
        return face.normalAt(*face.Surface.parameter(v))
    for k in range(3):          # the third edge: the one the fillets leave sharp
        a, b = [i for i in range(3) if i != k]
        top = next((f for f in faces[a] if any(f.isSame(g) for g in faces[b])), None)
        if top is None:
            continue
        up, d1, d2 = out_of(top), dirs[a], dirs[b]
        n1, n2 = (out_of(next(f for f in faces[i] if not f.isSame(top))) for i in (a, b))
        theta = math.pi - up.getAngle(n1)       # between the top and a side
        if abs(theta - math.pi + up.getAngle(n2)) > 1e-7 or dirs[k].dot(up) > -1e-6:
            continue
        size = r / math.tan(theta / 2.0)        # from the edge to where the fillet starts
        foot = dirs[k] * (size * math.sin(theta) / -dirs[k].dot(up))
        if solid.distToShape(Part.Vertex(v + foot))[0] < 1e-6 < solid.distToShape(vertex)[0]:
            break
    else:
        return None
    inside = n1.dot(d2) > 0
    phi = d1.getAngle(d2)
    corner = (d1 + d2) * ((-1.0 if inside else 1.0) / math.sin(phi))
    grow = ROUND_REACH - 1.0
    # the fillet's section (how far in from the edge, depth, weight) times the arc seen from above
    section = ((size, 0.0, 1.0), (0.0, 0.0, math.sin(theta / 2.0)),
               (size * math.cos(theta), size * math.sin(theta), 1.0))
    plan = ((d1 * grow, 1.0), (d1 * 0.0, math.sin(phi / 2.0)), (d2 * grow, 1.0))
    patch = Part.BSplineSurface()
    patch.buildFromPolesMultsKnots(
        [[v + corner * o + d * (o - z / math.tan(theta)) - up * z for d, _w in plan] for o, z, _w in section],
        [3, 3], [3, 3], [0.0, 1.0], [0.0, 1.0], False, False, 2, 2, [[w * x for _d, x in plan] for _o, _z, w in section])
    arc = patch.uIso(0.0)
    ends = [arc.value(0.0), arc.value(1.0)]
    low = arc.copy()
    low.translate(foot)

    def flat(*curves):
        return Part.Face(Part.Wire([c.toShape() for c in curves]))
    line = Part.LineSegment
    floor = flat(line(v + foot, ends[0] + foot), low, line(ends[1] + foot, v + foot))
    walls = [flat(patch.vIso(t), line(v + foot, q + foot), line(q + foot, q)) for t, q in ((0.0, ends[0]), (1.0, ends[1]))]
    shell = Part.Shell([patch.toShape(), floor, arc.toShape().extrude(foot)] + walls)
    shell.sewShape()
    from . import safesolid
    fill = safesolid.solid(shell)
    if fill.Volume < 0:
        fill.reverse()
    space, fills = floor.extrude(foot * -2.0), [fill]
    if inside:
        beyond = flat(low, line(ends[1] + foot, v + corner * size + foot), line(v + corner * size + foot, ends[0] + foot))
        fills.append(beyond.extrude(foot * -1.0))
    holes = Part.Compound(fills).cut(base)      # a hole through the corner stays open
    out = solid.cut(space).fuse(fills)
    if holes.Volume > 1e-9:
        out = out.cut(holes)
    out = tidy(out)
    gone = solid.Volume - out.Volume
    if len(out.Solids) != 1 or not out.isValid() or not 0.0 < (-gone if inside else gone) < space.Volume:
        raise RuntimeError("Round corners could not be made at this corner. Try a smaller radius.")
    return out.Solids[0]


_ENGULFED = []          # [(shape, edges, radii, faces)]: the last few seed answers (FilletQuickLean)
_IN_KEEP = [False]


def _lean_on():
    try:
        return App.ParamGet(_FW_PARAMS).GetBool("FilletQuickLean", True)
    except Exception:
        return True


def engulfed_faces(shape, edges, radii, whole=True):
    """See _engulfed_faces. The seeds (whole=False) are remembered for the same part, edges and
    radii: the Fillet page asks for them (Keep features note) and the rebuild asks again for the
    same pick, 0.8 s each on an 806-face plate."""
    if whole or not _lean_on():
        return _engulfed_faces(shape, edges, radii, whole)
    edges, radii = list(edges), [float(r) for r in radii]
    if len(edges) > 200:
        return _engulfed_faces(shape, edges, radii, whole)
    for row in _ENGULFED:
        s, es, rs, out = row
        if len(es) == len(edges) and s.isSame(shape) and _same_picks(es, rs, edges, radii):
            return list(out)
    out = _engulfed_faces(shape, edges, radii, whole)
    _ENGULFED.insert(0, (shape, edges, radii, list(out)))
    del _ENGULFED[4:]
    return out


def _same_picks(es, rs, edges, radii):
    """The same edges with the same radii, in any order (the page lists them in pick order, the
    rebuild in edge order). The answer does not depend on the order."""
    left = list(zip(es, rs))
    for e, r in zip(edges, radii):
        k = next((i for i, (a, b) in enumerate(left) if b == r and a.isSame(e)), None)
        if k is None:
            return False
        left.pop(k)
    return not left


def _page_quick(obj):
    return _page_quick_target(obj) is not None


def _page_quick_target(obj):
    """obj is the feature of the open Fillet page and that page previews the quick way: a
    rebuild FreeCAD or FreeWorks starts outside the page's own preview (rebuilding past a failed
    feature) is a preview too, and must not do the full work that OK does (5.8 s on a pick)."""
    if not _lean_on():
        return None
    try:
        from . import filletpm
        pg = filletpm.current()
        f = getattr(pg, "feature", None) if pg is not None else None
        if f is None or getattr(f, "Name", None) != obj.Name or f.Document is not obj.Document:
            return None
        return pg if pg._quick_preview() else None
    except Exception:
        return None


def _memo_holds(base):
    return any(row[0].isSame(base) for row in list(_DEFEAT.values()))


def _engulfed_faces(shape, edges, radii, whole=True):
    """Faces of features (bosses, cuts) inside the fillet's reach of the picked edges: not one
    of the faces the edges join, not a face at an edge's end, and within the radius. whole: with
    every face joined to them (the whole boss or cut, see _whole_features)."""
    import Part
    pairs = list(zip(edges, radii))
    if not pairs:
        return []
    near, ends = [], []
    coarse = App.BoundBox()
    sweeps = []
    for e, r in pairs:
        ends += list(e.Vertexes)
        # Only use analytical bounds for straight sweeps. A circular
        # section of radius r stays within the spine box enlarged by r.
        if coarse is not None:
            try:
                box = App.BoundBox(e.BoundBox)
                if isinstance(e.Curve, Part.Line) and box.isValid() and r > 0:
                    box.enlarge(float(r) + 1e-4)
                    coarse.add(box)
                    sweeps.append(box)
                else:
                    coarse = None
            except Exception:
                coarse = None
    excluded = {}
    for item in ends:
        excluded.setdefault(item.hashCode(), []).append(item)

    def touching(item):
        # Hash collisions do not imply topological identity.
        return any(item.isSame(other) for other in excluded.get(item.hashCode(), ()))

    # Skip topology walks too when all potential faces meet a picked vertex.
    def in_reach(face):
        if coarse is None:
            return True
        # The combined box of a perimeter contains every interior hole.
        # Each straight sweep has to reach the face individually before
        # the compound can overlap it. Keep exact tests for all survivors.
        bounds = face.BoundBox
        return coarse.intersect(bounds) and any(b.intersect(bounds) for b in sweeps)

    all_faces = shape.Faces
    dense = coarse is not None and len(sweeps) >= 64 and len(excluded) >= .9 * len(all_faces)

    def candidate(face):
        # On a nearly complete selection, most faces share a picked
        # vertex. Avoid scanning hundreds of sweep boxes for those.
        if dense:
            if not coarse.intersect(face.BoundBox):
                return False
            return not any(touching(v) for v in face.Vertexes) and in_reach(face)
        return in_reach(face) and not any(touching(v) for v in face.Vertexes)

    candidates = [f for f in all_faces if candidate(f)]
    if not candidates:
        return []
    for edge, _ in pairs:
        near.extend(shape.ancestorsOfType(edge, Part.Face))
    for face in near:
        excluded.setdefault(face.hashCode(), []).append(face)
    candidates = [f for f in candidates if not touching(f)]
    if not candidates:
        return []
    tubes = []
    for e, r in pairs:
        try:
            tubes.append(Part.Wire([e]).makePipeShell([Part.Wire(Part.makeCircle(
                r, e.valueAt(e.FirstParameter), e.tangentAt(e.FirstParameter)))], True, True))
        except Exception:
            a = e.valueAt(e.FirstParameter)
            b = e.valueAt(e.LastParameter)
            tubes.append(Part.makeCylinder(r, (b - a).Length, a, b - a))
        # A positive common area with just one sweep proves membership
        # in the full zone. A miss proves nothing, so keep the full test.
        # Only probe long straight selections with one face left to check.
        if len(tubes) == 1 and len(pairs) >= 24 and len(candidates) == 1 and coarse is not None:
            try:
                hit = candidates[0].common(tubes[0]).Area > 1e-6
            except Exception:
                hit = False
            if hit:
                return _whole_features(shape, candidates, near) if whole else candidates
    zone = Part.makeCompound(tubes)
    bounds = App.BoundBox(zone.BoundBox)
    bounds.enlarge(1e-4)
    boxes = None
    if len(tubes) > 1 and _reach_boxes_on():
        # picks far apart (holes across a plate): the zone's box covers most of the part, so
        # test each face only against the tubes whose own box it meets (same answer: a tube
        # whose box misses the face adds nothing to the common)
        try:
            boxes = []
            for t in tubes:
                b = App.BoundBox(t.BoundBox)
                b.enlarge(1e-4)
                boxes.append(b)
        except Exception:
            boxes = None
    out = []
    for f in candidates:
        fb = f.BoundBox
        if not bounds.intersect(fb):
            continue
        try:
            if boxes is None:
                hit = [zone]
            else:       # a face further from an edge than its radius has nothing in its tube; that is quicker to ask
                hit = [t for t, b, (e, r) in zip(tubes, boxes, pairs) if b.intersect(fb) and f.distToShape(e)[0] < 1.01 * r + 1e-3]
            if any(f.common(t).Area > 1e-6 for t in hit):
                out.append(f)
        except Exception:
            continue
    return _whole_features(shape, out, near) if whole else out


def _reach_boxes_on():
    try:
        return App.ParamGet(_FW_PARAMS).GetBool("FilletReachBoxes", True)
    except Exception:
        return True


def _whole_features(shape, seeds, near):
    """The seeds and every face joined to them up to the faces the picked edges join: the
    whole boss or cut (its cap too), which OpenCascade's defeaturing needs to take it out."""
    owners = {}             # the faces at each edge, in the part's order (asking for each edge took 1 s on 800 faces)
    for g in shape.Faces:
        for e in g.Edges:
            row = owners.setdefault(e.hashCode(), [])
            if not any(x.isSame(e) and h.isSame(g) for x, h in row):
                row.append((e, g))
    out = list(seeds)
    todo = list(seeds)
    seen = {}
    for g in out + list(near):
        seen.setdefault(g.hashCode(), []).append(g)
    while todo:
        f = todo.pop()
        for e in f.Edges:
            for x, g in owners.get(e.hashCode(), ()):
                if not x.isSame(e) or any(g.isSame(o) for o in seen.get(g.hashCode(), ())):
                    continue
                out.append(g)
                todo.append(g)
                seen.setdefault(g.hashCode(), []).append(g)
        if len(out) > 200:
            return list(seeds)      # it ran into the whole part: keep to what is in reach
    return out


MANY = 24       # more faces than this are no boss or cut
TOO_LARGE = "The size is too large for the faces beside the edges: make it smaller."


def _too_much(base, faces, near=(), many=MANY):
    """Not a feature under the fillet: the far side of a wall the radius is thicker than (a flat
    face facing the opposite way to a face the edge joins), or more faces or area than a boss or
    cut has (a handful of faces, a small part of the part's area)."""
    try:
        if len(faces) > many or sum(f.Area for f in faces) > 0.25 * base.Area:
            return True
        flats = [n for n in (_normal(f) for f in near) if n is not None]
        for f in faces:
            m = _normal(f)
            if m is not None and any(m.dot(n) < -1 + 1e-6 for n in flats):
                return True
        return False
    except Exception:
        return True


def _normal(face):
    """The outward normal of a flat face, else None."""
    try:
        if type(face.Surface).__name__ != "Plane":
            return None
        u, v = face.Surface.parameter(face.CenterOfMass)
        return face.normalAt(u, v)
    except Exception:
        return None


_FW_PARAMS = "User parameter:BaseApp/Preferences/Mod/FreeWorks"
DEFEAT_MEMO = "FilletDefeatMemo"     # switch: remember OpenCascade's defeaturing per part shape + faces
_DEFEAT = {}                          # (shape hash, face numbers) -> (the base itself, "ok"/"err", result or error text)
# The base is kept in the entry: hashCode() is the shape's address, and a rebuilt part can land at the
# address of a freed one; holding the base keeps its address taken, and isSame() confirms the match.
_DEFEAT_KEEP = 8


QUICK = [False]      # set by filletpm while its page builds the live preview (switch FilletQuickPreview)
SKIPPED = set()      # what a quick preview left for OK: "keep" (Keep features), "rescue" (FreeWorks' passes)


def quick_skip(what):
    """True when a slow step is left for OK because a live preview is building."""
    if QUICK[0]:
        SKIPPED.add(what)
        return True
    return False


def _defeat_memo_on():
    try:
        return App.ParamGet(_FW_PARAMS).GetBool(DEFEAT_MEMO, True)
    except Exception:
        return True


PIECE_PROP = "CleanedByPiece"
_PIECE = [False]        # set while a feature that has PIECE_PROP builds


def use_piece(obj):
    """This new fillet takes features out by their outlines (switch FilletCleanPiece, on). Never a fillet that was there
    before, not even when it is edited: the edges come out in another order, and a chamfer after it that names Edge112
    would sit on another hole, without a message."""
    try:
        if "KeepFeatures" not in obj.PropertiesList or not App.ParamGet(_FW_PARAMS).GetBool("FilletCleanPiece", True):
            return
        if PIECE_PROP not in obj.PropertiesList:
            obj.addProperty("App::PropertyBool", PIECE_PROP, "Fillet Options",
                            "Features under the fillet are taken out by their outlines (quicker)")
            obj.setEditorMode(PIECE_PROP, 2)
        setattr(obj, PIECE_PROP, True)
    except Exception as _fw_err:
        _fw_log("setbackfillet.py:use_piece", _fw_err)


def _take_out(base, faces):
    """base.defeaturing(faces), by the features' outlines where that can be done: OpenCascade goes through the whole
    part for every feature (20 countersinks of an 806-face plate: 22 s, and a minute with the window's own work)."""
    if _PIECE[0]:
        try:
            out = _without_outlines(base, faces)
            if out is not None:
                return out
        except Exception as _fw_err:
            _fw_log("setbackfillet.py:take_out", _fw_err)
    return base.defeaturing(faces)


def _without_outlines(base, faces, whole=False, near=()):
    """The part without these faces, where each feature they make stands inside the faces round it: those faces lose the
    feature's outline, and all others stay as they are, in their order. None when a feature runs over an edge.
    whole: the rest of each feature goes too (the bore under a countersink), up to those outlines, but none of near."""
    import Part
    from . import soundshape
    if len(base.Solids) != 1:
        return None
    base = base.Solids[0]

    def held(face, places):
        return any(face.isSame(f) for f in places.get(face.hashCode(), ()))
    taken, kept = {}, {}
    for f in faces:
        taken.setdefault(f.hashCode(), []).append(f)
    for f in near:
        kept.setdefault(f.hashCode(), []).append(f)
    faces, outlines, seen = list(faces), [], set()
    for f in faces:                             # grows on the way
        for e in f.Edges:
            for g in base.ancestorsOfType(e, Part.Face):
                if held(g, taken):
                    continue
                wire = next(w for w in g.Wires if any(e.isSame(x) for x in w.Edges))
                if wire.isSame(g.OuterWire):
                    if not whole or held(g, kept) or len(faces) >= 200:
                        return None
                    taken.setdefault(g.hashCode(), []).append(g)
                    faces.append(g)
                elif (g.hashCode(), wire.hashCode()) not in seen:
                    seen.add((g.hashCode(), wire.hashCode()))
                    outlines.append((g, wire))
    outlines = [(g, w) for g, w in outlines if not held(g, taken)]
    if not outlines or whole and _too_much(base, faces, near, len(faces)) \
            or not all(any(held(h, taken) for h in base.ancestorsOfType(x, Part.Face)) for _g, w in outlines for x in w.Edges):
        return None
    out = base.removeShape(faces + [w for _g, w in outlines])
    if out.isNull() or len(out.Solids) != 1 or not out.isClosed() \
            or len(out.Faces) != len(base.Faces) - len(faces) or not soundshape.sound(out):
        return None
    return out.Solids[0]


def _defeature(base, faces):
    """base.defeaturing(faces), remembered: a Fillet rebuilds several times while its page is open
    (preview, the hair-less retries, every radius typed, OK) and OpenCascade's defeaturing of the
    same faces of the same part gives the same answer each time; on a part like saddle it takes
    20 s or more and fails, every time. The part's shape hash changes whenever the part before
    the fillet rebuilds, so a changed part is always worked out again."""
    if not _defeat_memo_on():
        if quick_skip("keep"):
            raise RuntimeError("Keep features is worked out on OK.")
        return _take_out(base, faces)
    try:
        all_faces = base.Faces
        nums = []
        for f in faces:
            k = next((i for i, g in enumerate(all_faces, 1) if g.isSame(f)), None)
            if k is None:
                if quick_skip("keep"):
                    raise RuntimeError("Keep features is worked out on OK.")
                return _take_out(base, faces)
            nums.append(k)
        key = (base.hashCode(), round(base.Volume, 6), len(all_faces), tuple(sorted(nums)),
               _PIECE[0])       # the two ways give the edges in another order: a fillet must get its own
    except Exception:
        return _take_out(base, faces)
    hit = _DEFEAT.get(key)
    if hit is not None and not hit[0].isSame(base):
        hit = None                      # another part at the same address: work it out again
        _DEFEAT.pop(key, None)
    if hit is not None:
        _kept, kind, value = hit
        if kind == "err":
            raise RuntimeError(value)
        return value.copy() if value is not None else None
    if quick_skip("keep"):
        raise RuntimeError("Keep features is worked out on OK.")
    try:
        got = _take_out(base, faces)
    except Exception as err:
        _remember(key, (base, "err", str(err)))
        raise
    _remember(key, (base, "ok", got.copy() if got is not None else None))
    return got


def _remember(key, row):
    _DEFEAT[key] = row
    while len(_DEFEAT) > _DEFEAT_KEEP:
        _DEFEAT.pop(next(iter(_DEFEAT)))


def without_features(base, pairs, rounds=False):
    """(base with the engulfed features taken out, pairs on its edges); unchanged when none. rounds: the sizes are radii."""
    from . import keepover
    if keepover.active():
        return keepover.without_pairs(base, pairs, rounds)
    source_edges = base.Edges
    edges = [source_edges[i - 1] for i, r in pairs]
    seeds = engulfed_faces(base, edges, [r for i, r in pairs], whole=False)
    if not seeds:
        return base, pairs
    if _IN_KEEP[0] and QUICK[0] and _lean_on() and not _memo_holds(base) \
            and not (_PIECE[0] and base.countElement("Face") <= 200):       # by their outlines: quick on a small part
        # the preview skips the defeaturing anyway (worked out on OK): finding the whole
        # features to take off (3 s a pick on an 806-face plate) was thrown away
        quick_skip("keep")
        raise RuntimeError("Keep features is worked out on OK.")
    if len(seeds) > MANY:
        raise RuntimeError(TOO_LARGE)       # _too_much says so of every try below; finding the whole features took 1 s
    import Part
    from . import soundshape
    near = [f for e in edges for f in base.ancestorsOfType(e, Part.Face)]
    clean = None
    too_big = True          # pkg429: every try reached the part's own walls, not a feature
    # A cylinder wall alone can be ignored when a different boss comes
    # out successfully. Include its simple end cap even if the sweep misses
    # it. Avoid growing a through-hole selection into the plate's other side.
    whole = _whole_features(base, seeds, near)
    first = list(seeds)
    if len(whole) > len(seeds) and len(seeds) <= 24:
        for face in whole[len(seeds):]:
            ring = face.Edges
            if (len(ring) == 1 and isinstance(face.Surface, Part.Plane)
                    and ring[0].isClosed() and isinstance(ring[0].Curve, Part.Circle)
                    and any(ring[0].isSame(e) for wall in seeds for e in wall.Edges)):
                first.append(face)
    if _PIECE[0] and _IN_KEEP[0]:
        # Keep features puts back what was taken, all of it or a part: whole features go by their outlines, at once
        try:
            clean = _without_outlines(base, seeds, True, near)
        except Exception as _fw_err:
            _fw_log("setbackfillet.py:outlines", _fw_err)
    for faces in () if clean is not None else (first, whole) if len(first) < len(whole) else (first,):
        if _too_much(base, faces, near):
            # a radius reaching the part's own walls (R10 round a shelled 8 mm flange took its
            # inside walls and bottom): OpenCascade's defeaturing of those never came back and
            # froze FreeCAD as the Fillet page opened; these are no feature to take off
            continue
        too_big = False
        try:
            got = _defeature(base, faces)
        except Exception:
            continue
        if got is None or got.isNull() or not soundshape.sound(got) or abs(got.Volume - base.Volume) < 1e-9:
            continue
        clean = got
        break
    if clean is None:
        if too_big:
            # pkg429: the size runs past the faces beside the edge (Chamfer 60 mm on a 40 x 30 x 20
            # block said "features under the fillet" on the Chamfer page)
            raise RuntimeError(TOO_LARGE)
        raise RuntimeError("The features under the edges could not be taken out: tick Keep features.")
    if len(clean.Solids) == 1:
        clean = clean.Solids[0]
    clean_edges = clean.Edges
    out = {}
    for i, r in pairs:
        e = source_edges[i - 1]
        m = e.valueAt((e.FirstParameter + e.LastParameter) / 2.0)
        for k, g in enumerate(clean_edges, 1):
            if _goes_through(g, m):
                out[k] = r
    return clean, sorted(out.items())


def _goes_through(edge, point):
    """The point is on the edge. Its box is asked first: the distance to each edge of an 806-face plate took 1 s."""
    box = edge.BoundBox
    if box.isValid():
        box.enlarge(1e-3)
        if not box.isInside(point):
            return False
    return edge.distToShape(Part_vertex(point))[0] < 1e-6


def Part_vertex(p):
    import Part
    return Part.Vertex(p)


ROUND_REACH = 1.5     # Round corners: how far back along each edge, in fillet radii


def mitre_corners(base, pairs, skip=()):
    """(vertex, directions, distances) of every corner where two or more picked edges meet,
    not all the edges there are picked, and the picked ones are not tangent: FreeCAD's fillets
    meet there in a sharp mitre."""
    radius = dict(pairs)
    if len(radius) < 2:
        return []
    # Build the incidence list once. Re-reading all edges at each vertex
    # materializes the entire plate thousands of times on a perforated face.
    incident = {}
    for i, edge in enumerate(base.Edges, 1):
        if edge.isClosed() or edge.Length <= 1e-9:
            continue
        for endpoint in edge.Vertexes:
            kind, index = base.findSubShape(endpoint)
            if kind == "Vertex":
                incident.setdefault(index, []).append((i, edge))
    out = []
    used = {}
    for index, v in enumerate(base.Vertexes, 1):
        linked = incident.get(index)
        if not linked or any((v.Point - x.Point).Length < 1e-7 for x in skip):
            continue
        idx, edges = zip(*linked)
        picked = [i for i in idx if i in radius]
        if len(picked) < 2 or len(picked) == len(edges):
            continue
        dirs = [_away(e, v) for e in edges]
        pd = [d for d, i in zip(dirs, idx) if i in radius]
        if all(abs(abs(a.dot(b)) - 1) < 1e-6 for a in pd for b in pd):
            continue        # tangent (one smooth run of edges): no mitre
        reach = ROUND_REACH * max(radius[i] for i in picked)
        for i in picked:
            used[i] = used.get(i, 0.0) + reach      # a corner at each end shares the edge
        if any(max(reach, used.get(i, 0.0)) >= e.Length - 1e-9 for i, e in linked):
            raise RuntimeError("Round corners: an edge at a corner is shorter than %s the radius."
                               % ROUND_REACH)
        out.append((v, dirs, [reach] * len(dirs)))
    return out


def _edge_on(shape, edge):
    """The index (1-based) of shape's edge that edge lies on (by its middle), else None."""
    m = edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2.0)
    return next((k for k, g in enumerate(shape.Edges, 1) if _goes_through(g, m)), None)


def ordered_fillet(base, pairs, first):
    """base filleted with the edges in first (indices) first, then the rest over them."""
    from . import multiradius
    head = [(i, r) for i, r in pairs if i in first]
    rest = [(i, r) for i, r in pairs if i not in first]
    if not head or not rest:
        return multiradius.multi_fillet(base, pairs)
    out = multiradius.multi_fillet(base, head)
    moved = []
    for i, r in rest:
        k = _edge_on(out, base.Edges[i - 1])
        if k is None:
            raise RuntimeError("An edge was lost under the first fillet of the corner.")
        moved.append((k, r))
    return multiradius.multi_fillet(out, moved)


def corner_alternatives(base, pairs, vertex):
    """[(label, key, shape)] for the corner at vertex: the fillets together, one of the corner's
    edges first, and run round; only shapes that differ."""
    radius = dict(pairs)
    edges = vertex_edges(base, vertex)
    idx = [next((i for i, g in enumerate(base.Edges, 1) if g.isSame(e)), None) for e in edges]
    picked = [i for i in idx if i in radius]
    out = []

    def add(label, key, shape):
        if shape is None or shape.isNull() or not shape.isValid():
            return
        if any(abs(shape.Volume - s.Volume) < 1e-6 and len(shape.Faces) == len(s.Faces) for _l, _k, s in out):
            return
        out.append((label, key, shape))
    try:
        add("Default", "", setback_fillet(base, pairs, []))
    except Exception as _fw_err:
        _fw_log("setbackfillet.py:340", _fw_err)
    for n, i in enumerate(picked, 1):
        try:
            add("Edge %d first" % n, "Edge%d" % i, ordered_fillet(base, pairs, [i]))
        except Exception:
            continue
    try:
        add("Round", "round", setback_fillet(base, pairs, [], False, [(vertex, "round")]))
    except Exception as _fw_err:
        _fw_log("setbackfillet.py:349", _fw_err)
    return out


def _separate_corners(base, solids, pairs, setbacks, round_corners, corners):
    """Trim and patch within each owner. A corner region can cross into its neighbour."""
    import Part
    if len(base.Faces) != sum(len(s.Faces) for s in solids):
        raise RuntimeError("Select corners on separate solids.")
    edges = base.Edges
    jobs = [([], [], []) for _ in solids]
    owners = {}
    for index, radius in pairs:
        edge = edges[index - 1]
        matches = []
        for k, solid in enumerate(solids):
            kind, local = solid.findSubShape(edge)
            if kind == "Edge":
                matches.append((k, local))
        if len(matches) != 1:
            raise RuntimeError("Select an edge on one solid.")
        k, local = owners[index] = matches[0]
        jobs[k][0].append((local, radius))

    def owner(vertex):
        hits = [k for k, solid in enumerate(solids) if solid.findSubShape(vertex)[0] == "Vertex"]
        if len(hits) != 1 or not jobs[hits[0]][0]:
            raise RuntimeError("Select a corner on the solid being filleted.")
        return hits[0]

    def local_edge(k, index):
        if index not in owners or owners[index][0] != k:
            raise RuntimeError("Select the fillet edges on the same solid as the corner.")
        return owners[index][1]

    for vertex, rows in setbacks:
        k = owner(vertex)
        jobs[k][1].append((vertex, [(local_edge(k, i), d) for i, d in rows]))
    for vertex, first in corners:
        k = owner(vertex)
        jobs[k][2].append((vertex, first if first == "round" else local_edge(k, first)))
    for k, (local_pairs, local_setbacks, local_corners) in enumerate(jobs):
        if local_pairs:
            out = setback_fillet(solids[k], local_pairs, local_setbacks, round_corners, local_corners)
            if len(out.Solids) != 1 or not out.isValid():
                raise RuntimeError("The corner could not be made on the selected solid.")
            solids[k] = out.Solids[0]
    return bodynames.compound(solids)


def setback_fillet(base, pairs, setbacks, round_corners=False, corners=()):
    """base filleted with (edge index, radius) pairs, then every (vertex, [(edge index,
    distance)]) setback corner cut back and blended; with round_corners, every mitre corner
    too. corners: [(vertex, "round" or edge index filleted first)] from the Corner tab."""
    from . import multiradius
    if setbacks or round_corners or corners:
        solids = base.Solids
        if len(solids) > 1:
            return _separate_corners(base, solids, pairs, setbacks, round_corners, corners)
    first = [c for v, c in corners if c != "round"]
    out = ordered_fillet(base, pairs, first) if first else multiradius.multi_fillet(base, pairs)
    rounds = [v for v, c in corners if c == "round"]
    skip = [v for v, _rows in setbacks]
    if round_corners:
        for vertex, dirs, dists in mitre_corners(base, pairs, skip):
            out = _rounded(out, base, vertex, dirs, dists)
            skip.append(vertex)
    radius = dict(pairs)
    for vertex in rounds:
        if any((vertex.Point - v.Point).Length < 1e-7 for v in skip):
            continue
        edges = vertex_edges(base, vertex)
        picked = [radius[i] for i, e in ((next((i for i, g in enumerate(base.Edges, 1) if g.isSame(e)), None), e)
                                         for e in edges) if i in radius]
        if not picked:
            continue
        reach = ROUND_REACH * max(picked)
        out = _rounded(out, base, vertex, [_away(e, vertex) for e in edges], [reach] * len(edges))
    radius = dict(pairs)
    for vertex, rows in setbacks:
        dirs, dists = [], []
        for i, s in rows:
            if i not in radius:
                raise RuntimeError("A setback vertex needs all its edges in Items To Fillet.")
            if s <= radius[i] + 1e-9:
                raise RuntimeError("Setback distances must be larger than the fillet radius.")
            e = base.Edges[i - 1]
            if s >= e.Length - 1e-9:
                raise RuntimeError("A setback distance is as long as an edge at the vertex.")
            dirs.append(_away(e, vertex))
            dists.append(s)
        out = setback_corner(out, vertex, dirs, dists)
    return out


def _rounded(solid, base, vertex, dirs, dists):
    """The corner at vertex run round: the exact blend where it applies, else the filled patch."""
    out = round_corner(solid, base, vertex, dists[0] / ROUND_REACH)
    if out is not None:
        return out
    out = setback_corner(solid, vertex, dirs, dists)
    if solid.Volume < base.Volume and out.cut(base).Volume > 1e-6:
        raise RuntimeError("Round corners could not be made at this corner.")
    return out


def _clean(base, pairs, setbacks):
    """Keep features off: the base without its engulfed features, with the picked edges and
    setback corners found again on it."""
    clean, new_pairs = without_features(base, pairs, True)
    if clean is base:
        return base, pairs, setbacks
    old_to_new = {}
    for i, r in pairs:
        e = base.Edges[i - 1]
        m = e.valueAt((e.FirstParameter + e.LastParameter) / 2.0)
        k = next((k for k, g in enumerate(clean.Edges, 1) if _goes_through(g, m)), None)
        old_to_new[i] = k
    out = []
    for vertex, rows in setbacks:
        v = next((x for x in clean.Vertexes if (x.Point - vertex.Point).Length < 1e-7), None)
        if v is None:
            continue
        out.append((v, [(old_to_new.get(i), s) for i, s in rows if old_to_new.get(i)]))
    return clean, new_pairs, out


def _corner_reference(base, item, kind):
    """Resolve corner references on the selected solid, including detached copies."""
    from . import multiradius
    found, index = base.findSubShape(item)
    if found == kind:
        return item if kind == "Vertex" else index
    if kind == "Vertex":
        matches = (v for v in base.Vertexes if (v.Point - item.Point).Length < 1e-7)
    else:
        matches = (i for i, e in enumerate(base.Edges, 1) if multiradius._same_edge(e, item))
    result = next(matches, None)
    if next(matches, None) is not None:
        raise RuntimeError("More than one corner matches. Select the corner on the current body.")
    return result


class SetbackFilletFeature:
    def __init__(self, obj):
        self.setup(obj)
        obj.Proxy = self

    def setup(self, obj):
        props = obj.PropertiesList
        if "Base" not in props:
            obj.addProperty("App::PropertyLinkSub", "Base", "Fillet", "Items to fillet")
        if "Radius" not in props:
            obj.addProperty("App::PropertyLength", "Radius", "Fillet", "Radius")
            obj.Radius = 1.0
        if "ItemRadii" not in props:
            obj.addProperty("App::PropertyFloatList", "ItemRadii", "Fillet",
                            "Multi Radius Fillet: each item's radius, in mm, in the order of Base")
        if "SetbackVertices" not in props:
            obj.addProperty("App::PropertyStringList", "SetbackVertices", "Setback Parameters",
                            "Setback vertices (vertices of the base)")
        if "SetbackEdges" not in props:
            obj.addProperty("App::PropertyStringList", "SetbackEdges", "Setback Parameters",
                            "Vertex/Edge of every setback distance (names in the base)")
        if "KeepFeatures" not in props:
            obj.addProperty("App::PropertyBool", "KeepFeatures", "Fillet Options",
                            "Off: the fillet rolls over the bosses and cuts inside its radius")
            obj.KeepFeatures = True
        if "RoundCorners" not in props:
            obj.addProperty("App::PropertyBool", "RoundCorners", "Fillet Options",
                            "The fillets run round the corners where they meet")
            obj.RoundCorners = False
        if "CornerFirst" not in props:
            obj.addProperty("App::PropertyStringList", "CornerFirst", "Fillet Options",
                            "FilletXpert Corner: Vertex/Edge filleted first at that corner, or Vertex/round")
        if "SetbackDistances" not in props:
            obj.addProperty("App::PropertyFloatList", "SetbackDistances", "Setback Parameters",
                            "Setback distances, in mm, in the order of SetbackEdges")
        setup_partial(obj)
        from . import keepover
        keepover.setup(obj, "Fillet Options")
        if "SetbackRefs" not in props:
            # the setback and corner names as a link, so FreeCAD renames them with the part
            obj.addProperty("App::PropertyLinkSub", "SetbackRefs", "Setback Parameters",
                            "The vertices and edges the setback and corner lists name (kept up to date)")
            obj.addProperty("App::PropertyStringList", "SetbackRefNames", "Setback Parameters",
                            "The names in SetbackRefs when they were last written")
            obj.setEditorMode("SetbackRefs", 2)
            obj.setEditorMode("SetbackRefNames", 2)

    def execute(self, obj):
        if "StopAtTangent" not in obj.PropertiesList or "SetbackRefs" not in obj.PropertiesList:
            self.setup(obj)
        follow_names(obj)
        page = _page_quick_target(obj) if not QUICK[0] else None
        if page:
            QUICK[0] = True
            skipped = set(SKIPPED)
            SKIPPED.clear()
        _PIECE[0] = bool(getattr(obj, PIECE_PROP, False))
        from . import keepover
        try:
            whole = keepover.on(self._execute)(obj)
        finally:
            _PIECE[0] = False
            if page:
                QUICK[0] = False
                # what this build left for OK must reach the page too, or OK could keep a quick
                # result (review F1: the page only copies SKIPPED when its own preview ends)
                try:
                    page._skipped = set(getattr(page, "_skipped", None) or ()) | set(SKIPPED)
                    if SKIPPED:
                        page._quick_built = True
                except Exception as _fw_err:
                    _fw_log("setbackfillet.py:sticky skipped", _fw_err)
                SKIPPED.update(skipped)
        obj.Shape = whole

    def _execute(self, obj):
        from . import multiradius
        base = obj.BaseFeature.Shape if obj.BaseFeature is not None else None
        if base is None or base.isNull():
            raise RuntimeError("Fillet needs a part")
        source = obj.Base[0] if obj.Base else obj.BaseFeature
        subs = multiradius.feature_subs(obj)
        if not subs and getattr(obj, "UseAllEdges", False):
            subs = [""]
        pairs = multiradius.edge_radii(base, source.Shape, subs, list(obj.ItemRadii), obj.Radius.Value)
        shape = source.Shape
        rows = {}
        for key, s in zip(obj.SetbackEdges, obj.SetbackDistances):
            vname, _sep, ename = key.partition(SEP)
            rows.setdefault(vname, []).append((ename, float(s)))
        setbacks = []
        for vname in obj.SetbackVertices:
            try:
                picked = shape.getElement(vname)
            except Exception:
                continue
            vertex = _corner_reference(base, picked, "Vertex")
            if vertex is None:
                continue
            out = []
            for ename, s in rows.get(vname, []):
                try:
                    g = shape.getElement(ename)
                except Exception:
                    continue
                i = _corner_reference(base, g, "Edge")
                if i is not None:
                    out.append((i, s))
            if len(out) < 3:
                raise RuntimeError("A setback vertex needs three or more filleted edges meeting at it.")
            setbacks.append((vertex, out))
        corners = []
        for key in obj.CornerFirst:
            vname, _sep, what = key.partition(SEP)
            try:
                picked = shape.getElement(vname)
            except Exception:
                continue
            vertex = _corner_reference(base, picked, "Vertex")
            if vertex is None:
                continue
            if what == "round":
                corners.append((vertex, "round"))
                continue
            try:
                g = shape.getElement(what)
            except Exception:
                continue
            i = _corner_reference(base, g, "Edge")
            if i is not None:
                corners.append((vertex, i))

        def make(some):
            if some is None:
                return self._build(obj, base, pairs, setbacks, corners)
            if setbacks:
                raise RuntimeError("Setback corners need whole edges. Clear the partial offsets or the setback vertices.")
            return self._build(obj, base, [(i, r) for i, r in pairs if i in some], [],
                               [(v, c) for v, c in corners if c == "round" or c in some])

        def finish(shape, spans):
            """Round corners where a partial edge runs right up to the corner."""
            for vertex, dirs, dists in mitre_corners(base, pairs) if obj.RoundCorners else ():
                meet = [i for i in dict(pairs) if any((v.Point - vertex.Point).Length < 1e-7 for v in base.Edges[i - 1].Vertexes)]

                def reaches(i):
                    e, (a, b) = base.Edges[i - 1], spans.get(i, (0.0, 1.0))
                    if (e.valueAt(e.FirstParameter) - vertex.Point).Length > 1e-7:
                        a, b = 1.0 - b, 1.0 - a
                    return a < 1e-9 and b * e.Length > dists[0]
                if any(i in spans for i in meet) and all(reaches(i) for i in meet):
                    shape = _rounded(shape, base, vertex, dirs, dists)
            return shape

        def build():
            return with_partial(obj, base, source.Shape, subs, dict(pairs), make, finish, obj.StopAtTangent)
        if setbacks or corners or obj.RoundCorners or not obj.KeepFeatures or is_partial(obj):
            return build()
        if obj.StopAtTangent:
            from . import ownround
            if len(ownround._run(base, [base.Edges[i - 1] for i, _r in pairs])) > len(pairs):
                return build()
        return multiradius.by_its_own(obj, base, pairs, build)

    def _build(self, obj, base, pairs, setbacks, corners):
        from . import keepover
        if not obj.KeepFeatures:
            whole = base
            base, pairs, setbacks = _clean(base, pairs, setbacks)
            corners = [(next((x for x in base.Vertexes if (x.Point - v.Point).Length < 1e-7), v),
                        c if c == "round" else _edge_on(base, obj.BaseFeature.Shape.Edges[c - 1]))
                       for v, c in corners]
            out = setback_fillet(base, pairs, setbacks, obj.RoundCorners, corners)
            return keepover.put_back(whole, base, out, False) if keepover.active() and base is not whole else out
        try:
            kept = keep_features(base, pairs, setbacks, obj.RoundCorners, corners, obj)
        except keepover.Refused:
            raise
        except Exception:
            kept = None
        # no feature in reach, or it could not be taken off and put back
        return kept if kept is not None else _round_now(base, pairs, setbacks, obj.RoundCorners, corners)

    # (these three sat after keep_features' return, inside that function, so the feature never had
    # them: an opened file did not get the newer properties until its first rebuild)
    def onDocumentRestored(self, obj):
        self.setup(obj)
        obj.Proxy = self
        from . import multiradius
        multiradius.restored_rims(obj)
        try:        # an older file: link the names now, while they still name the saved part
            follow_names(obj)
        except Exception as _fw_err:
            _fw_log("setbackfillet.py:restore", _fw_err)

    def dumps(self):
        return None

    def loads(self, state):
        return None


def _list_names(obj):
    names = []
    for v in obj.SetbackVertices:
        names.append(v)
    for key in list(obj.SetbackEdges) + list(obj.CornerFirst):
        v, _sep, what = key.partition(SEP)
        names.append(v)
        if what and what != "round":
            names.append(what)
    out = []
    for n in names:
        if n and n not in out:
            out.append(n)
    return out


def follow_names(obj):
    """SetbackVertices, SetbackEdges and CornerFirst name vertices and edges of the part as plain
    text (Vertex4, Edge7), which an edit before the fillet renumbers: the setback then went to
    another corner or the fillet failed, where SolidWorks keeps its setbacks. The same names are
    kept in SetbackRefs, a link FreeCAD renames with the part; here the lists take its new names."""
    source = obj.Base[0] if obj.Base else obj.BaseFeature
    if source is None:
        return
    link = obj.SetbackRefs
    was = list(obj.SetbackRefNames)
    if link is not None and link[0] == source and was and len(link[1]) == len(was):
        now = [sub.split(".")[-1] for sub in link[1]]
        moved = {w: n for w, n in zip(was, now) if n and not n.startswith("?") and n != w}
        if moved:
            def m(name):
                return moved.get(name, name)

            def key(text):
                v, sep, what = text.partition(SEP)
                return m(v) + sep + (what if what in ("", "round") else m(what))
            verts = [m(v) for v in obj.SetbackVertices]
            edges = [key(k) for k in obj.SetbackEdges]
            corners = [key(k) for k in obj.CornerFirst]
            if verts != list(obj.SetbackVertices):
                obj.SetbackVertices = verts
            if edges != list(obj.SetbackEdges):
                obj.SetbackEdges = edges
            if corners != list(obj.CornerFirst):
                obj.CornerFirst = corners
    names = _list_names(obj)
    current = [sub.split(".")[-1] for sub in link[1]] if link is not None and link[0] == source else None
    if names != was or current != names:
        try:
            obj.SetbackRefs = (source, names) if names else None
            obj.SetbackRefNames = names
        except Exception as _fw_err:
            _fw_log("setbackfillet.py:follow_names", _fw_err)


def setup_partial(obj):
    """The Partial Edge Parameters of a fillet or an Offset Face chamfer."""
    props = obj.PropertiesList
    if "PartialStart" not in props:
        for end in ("Start", "End"):
            obj.addProperty("App::PropertyEnumeration", "Partial" + end, "Partial Edge Parameters",
                            "%s condition of a partial edge fillet" % end)
            setattr(obj, "Partial" + end, list(PARTIAL_CONDITIONS))
            obj.addProperty("App::PropertyFloat", "Partial%sValue" % end, "Partial Edge Parameters",
                            "%s offset: a distance in mm, or a percentage of the edge" % end)
        obj.addProperty("App::PropertyBool", "PartialFlip", "Partial Edge Parameters",
                        "Measure from the edge's other end")
    if "PartialStartRef" not in props:
        # features-481: SolidWorks' Reference Offset (SW read 040b, FE-10): the end is where a vertex, a point,
        # a plane or a flat face meets the edge
        for end in ("Start", "End"):
            kept = str(getattr(obj, "Partial" + end, "None") or "None")
            setattr(obj, "Partial" + end, list(PARTIAL_CONDITIONS))
            setattr(obj, "Partial" + end, kept if kept in PARTIAL_CONDITIONS else "None")
            obj.addProperty("App::PropertyLinkSub", "Partial%sRef" % end, "Partial Edge Parameters",
                            "%s reference of a Reference Offset: a vertex, a point, a plane or a flat face" % end)
    if "PartialItems" not in props:
        obj.addProperty("App::PropertyStringList", "PartialItems", "Partial Edge Parameters",
                        "The offsets of each item that has its own, in the order of Base")
        obj.setEditorMode("PartialItems", 2)
    if "StopAtTangent" not in props:
        obj.addProperty("App::PropertyBool", "StopAtTangent", "Partial Edge Parameters",
                        "Tangent propagation off: only the picked edges, not the tangent edges they run into")
        obj.setEditorMode("StopAtTangent", 2)


def partial_row(start, end, flip):
    """One item's own offsets as PartialItems keeps them: start and end are (condition, value)."""
    return "%s;%.10g;%s;%.10g;%d" % (start[0], start[1], end[0], end[1], bool(flip))


def partial_of_row(text):
    """((condition, value), (condition, value), flip) of a PartialItems row, or None for the common offsets."""
    try:
        a, x, b, y, flip = text.split(";")
        return ((a, float(x)), (b, float(y)), flip == "1") if a in PARTIAL_CONDITIONS and b in PARTIAL_CONDITIONS else None
    except ValueError:
        return None


def is_partial(obj):
    return any(str(getattr(obj, "Partial" + end, "None") or "None") != "None" for end in ("Start", "End"))


def partial_span(obj):
    """(start, end) of a partial edge fillet as fractions of the edge (0 and 1: the whole edge)."""
    out = []
    for end in ("Start", "End"):
        kind = str(getattr(obj, "Partial" + end, "None") or "None")
        value = float(getattr(obj, "Partial%sValue" % end, 0.0) or 0.0)
        if kind == "Reference":
            value = _reference_shape(obj, getattr(obj, "Partial%sRef" % end, None))
        out.append((kind, value))
    return out[0], out[1], bool(getattr(obj, "PartialFlip", False))


def _reference_shape(obj, link):
    """The shape a Reference Offset names, in the body's coordinates (as the fillet's base), or None."""
    try:
        if not link or link[0] is None:
            return None
        import Part
        target, subs = link[0], [s for s in (link[1] or []) if s]
        shape = Part.getShape(target, subs[0] if subs else "", needSubElement=bool(subs), noElementMap=True)
        body = obj.getParentGeoFeatureGroup()
        if body is not None and target.getParentGeoFeatureGroup() is not body:
            # the shape comes in the coordinates of what holds the reference
            holder = target.getGlobalPlacement().multiply(target.Placement.inverse())
            shape = shape.copy()
            shape.Placement = body.getGlobalPlacement().inverse().multiply(holder).multiply(shape.Placement)
        return None if shape.isNull() else shape
    except Exception as _fw_err:
        _fw_log("setbackfillet.py:reference", _fw_err)
        return None


def _reference_at(edge, shape):
    """Where along the edge (0 its start, 1 its end) the reference meets it, or the nearest point to it."""
    if shape is None:
        raise RuntimeError("Reference Offset: pick a vertex, a point, a plane or a flat face for the reference.")
    faces = shape.Faces
    if len(faces) == 1 and faces[0].Surface.TypeId == "Part::GeomPlane":
        import Part
        face = faces[0]
        u0, u1, v0, v1 = face.ParameterRange
        at = face.valueAt(0.5 * (u0 + u1), 0.5 * (v0 + v1))        # the face's own placement included
        shape = Part.Plane(at, face.normalAt(0.5 * (u0 + u1), 0.5 * (v0 + v1))).toShape(-1e5, 1e5, -1e5, 1e5)
    _d, pairs, _info = edge.distToShape(shape)
    u = edge.Curve.parameter(pairs[0][0])
    u0, u1 = edge.FirstParameter, edge.LastParameter
    return min(1.0, max(0.0, (u - u0) / (u1 - u0))) if abs(u1 - u0) > 1e-12 else 0.0


def _end_fraction(edge, cond, which, flip):
    """The offset of one end as a fraction measured from that end (Reference: where the reference meets the
    edge, whichever way the edge is measured)."""
    kind, value = cond
    if kind == "Reference":
        t = _reference_at(edge, value)
        return t if (which == "start") != bool(flip) else 1.0 - t
    return _fraction(edge, kind, value)


def _fraction(edge, kind, value):
    if kind == "Distance":
        return max(0.0, value) / max(edge.Length, 1e-12)
    if kind == "Percentage":
        return max(0.0, value) / 100.0
    return 0.0


def _spans(obj, base, source, subs):
    """{edge index in base: (from, to)}, the stretch (0 to 1) of every picked edge that has offsets."""
    from . import multiradius
    common = partial_span(obj)
    rows = list(getattr(obj, "PartialItems", []))
    out = {}
    for k, sub in enumerate(subs):
        if not sub.split(".")[-1].startswith("Edge"):
            continue            # a face's edges are done whole
        start, end, flip = common
        own = partial_of_row(rows[k]) if k < len(rows) else None
        if own is not None:
            start, end = ((c[0], _reference_shape(obj, getattr(obj, "Partial%sRef" % which, None)))
                          if c[0] == "Reference" else c for which, c in (("Start", own[0]), ("End", own[1])))
            flip = own[2]
        if start[0] == "None" and end[0] == "None":
            continue
        index = multiradius.edge_radii(base, source, [sub], [], 1.0)[0][0]
        edge = base.Edges[index - 1]
        if edge.isClosed():
            raise RuntimeError("Partial Edge Parameters need an edge with two ends. Take the closed edge out of the list.")
        a = _end_fraction(edge, start, "start", flip)
        b = 1.0 - _end_fraction(edge, end, "end", flip)
        if flip:
            a, b = 1.0 - b, 1.0 - a
        if b - a < 1e-6:
            raise RuntimeError("The start and end offsets overlap: the partial fillet has no length.")
        if a > 1e-9 or b < 1.0 - 1e-9:
            out[index] = (a, b)
    return out


def _across(edge, at, reach):
    """A disc square to the edge at a fraction of it."""
    import Part
    u = edge.FirstParameter + (edge.LastParameter - edge.FirstParameter) * at
    return Part.Face(Part.Wire(Part.makeCircle(reach, edge.valueAt(u), edge.tangentAt(u))))


def _stretch(edge, a, b):
    """The edge between two fractions of it, a hair short of them."""
    hair = min(1e-3 / edge.Length, 0.01 * (b - a))
    u0, u1 = edge.FirstParameter, edge.LastParameter
    return edge.Curve.toShape(u0 + (u1 - u0) * (a + hair), u0 + (u1 - u0) * (b - hair))


def _contact(base, edge, size):
    """How far from the edge a fillet of radius size (or a chamfer) reaches, with room to spare."""
    import Part
    try:
        m = edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2.0)
        n1, n2 = (f.normalAt(*f.Surface.parameter(m)) for f in base.ancestorsOfType(edge, Part.Face))
        return max(3.0 * size, 1.5 * size * math.tan(n1.getAngle(n2) / 2.0)) + 1.0
    except Exception:
        return 3.0 * size + 1.0


def _run_on(shape, picks):
    """{edge index: {0.0 or 1.0: [index, ...]}}, the sharp edges that run on tangent from the ends of the picks."""
    from . import conicfillet
    out = {}
    for i in picks:
        edge = shape.Edges[i - 1]
        neighbours = conicfillet._tangent_neighbours(shape, [edge])
        for v in edge.Vertexes:
            away = conicfillet._direction_at(edge, v) * -1
            on = [shape.findSubShape(g)[1] for g in neighbours(v)
                  if conicfillet._direction_at(g, v).getAngle(away) < 1e-3 and conicfillet._sharp(shape, g)]
            if on:
                first = (edge.valueAt(edge.FirstParameter) - v.Point).Length < (edge.valueAt(edge.LastParameter) - v.Point).Length
                out.setdefault(i, {})[0.0 if first else 1.0] = on
    return out


def with_partial(obj, base, source, subs, sizes, make, finish=None, stop=False):
    """SolidWorks' Partial Edge Parameters: make(None) is base with every item filleted (or chamfered),
    make([edge index, ...]) with only those edges. Each picked edge keeps its work only between its own start
    and end offsets, the rest of it left sharp. sizes: {edge index in base: size} of all the items' edges.
    finish(shape, {edge index: (from, to)}) has the last word on a partial result.
    stop: Tangent propagation is off, so nothing runs on along the edges tangent to the picked ones."""
    import Part
    from BOPTools import SplitAPI
    spans = _spans(obj, base, source, subs) if is_partial(obj) or any(getattr(obj, "PartialItems", [])) else {}
    ends = _run_on(base, sizes) if stop or spans else {}

    def joints(i, others):
        """The ends of edge i where its work must not run on: into one of others, or out of the picks."""
        return [(i, t) for t, on in ends.get(i, {}).items() if any(j in others or stop and j not in sizes for j in on)]
    if not spans and not any(joints(i, ()) for i in ends):
        return make(None)

    def keep(out, done, ats, kept):
        """out with the work that done has along kept, cut off square at the fractions ats of the edges."""
        discs = [_across(base.Edges[i - 1], t, _contact(base, base.Edges[i - 1], sizes[i])) for i, t in ats]
        for work, join in ((base.cut(done), "cut"), (done.cut(base), "fuse")):
            if work.Volume < 1e-9:
                continue
            pieces = SplitAPI.slice(work, discs, "Split") if discs else work
            parts = [x for x in pieces.Solids if x.distToShape(kept)[0] < 1e-6]
            if parts:
                out = getattr(out, join)(parts)
        return out
    rest = [i for i in sizes if i not in spans]
    out = base
    if rest:
        done = make(rest if spans else None)
        ats = [at for i in rest for at in joints(i, spans)]
        out = keep(base, done, ats, Part.makeCompound([_stretch(base.Edges[i - 1], 0.0, 1.0) for i in rest])) if ats else done
    for i, (a, b) in spans.items():
        ats = [(i, a)] * (a > 0.0) + [(i, b)] * (b < 1.0) + joints(i, sizes)
        out = keep(out, make([i]), ats, _stretch(base.Edges[i - 1], a, b))
    if finish is not None:
        out = finish(out, spans)
    try:
        out = tidy(out)
    except Exception as _fw_err:
        _fw_log("setbackfillet.py:partial", _fw_err)
    if len(out.Solids) == 1:
        out = out.Solids[0]
    if out.isNull() or not out.isValid() or len(out.Solids) != len(base.Solids):
        raise RuntimeError("The partial edges could not be made at these sizes and offsets.")
    return out


def _round_now(base, pairs, setbacks, round_corners, corners):
    """setback_fillet, but past a cut that could not be taken off: FreeCAD's own fillet closes a bit of one now and then, and
    looks sound. Older parts keep theirs, and the live preview of a big part leaves it for OK."""
    from . import filletrescue, keepover
    if keepover.active() and not setbacks and not corners and not (QUICK[0] and base.countElement("Face") > 200):
        out = filletrescue.over_cuts(base, pairs)
        if out is not None:
            return out
    return setback_fillet(base, pairs, setbacks, round_corners, corners)


def keep_features(base, pairs, setbacks, round_corners, corners, obj):
    """Keep features on where FreeCAD's fillet runs into a boss or cut inside its radius: the
    edge is rounded as if the feature were not there, then the feature goes back on (its
    material added, its cut taken out), as SolidWorks does. None when there is no such feature."""
    _IN_KEEP[0] = True
    try:
        clean, new_pairs, new_setbacks = _clean(base, pairs, setbacks)
    finally:
        _IN_KEEP[0] = False
    if clean is base:
        return None
    new_corners = [(next((x for x in clean.Vertexes if (x.Point - v.Point).Length < 1e-7), v),
                    c if c == "round" else _edge_on(clean, obj.BaseFeature.Shape.Edges[c - 1]))
                   for v, c in corners]
    rounded = _round_now(clean, new_pairs, new_setbacks, round_corners, new_corners)
    from . import keepover
    if keepover.active():
        out = keepover.put_back(base, clean, rounded)
        return out if abs(out.Volume - base.Volume) > 1e-9 * base.Volume else None      # the round went with what was taken off
    added = base.cut(clean)
    taken = clean.cut(base)
    out = rounded
    if added.Volume > 1e-9:
        out = out.fuse(added)
    if taken.Volume > 1e-9:
        out = out.cut(taken)
    try:
        out = tidy(out)
    except Exception as _fw_err:
        _fw_log("setbackfillet.py:540", _fw_err)
    if len(out.Solids) == 1:
        out = out.Solids[0]
    from . import soundshape
    if out.isNull() or not soundshape.sound(out):
        return None
    return out


class SetbackFilletView:
    def __init__(self, vobj):
        vobj.Proxy = self

    def attach(self, vobj):
        self.Object = vobj.Object

    def getIcon(self):
        try:
            from . import icons
            icon = icons.family(ICON)
            if not icon.isNull():
                return icon
        except Exception as _fw_err:
            _fw_log("setbackfillet.py:572", _fw_err)
        return ""

    def claimChildren(self):
        return []

    def setEdit(self, vobj, mode=0):
        if mode != 0:
            return None
        import FreeCADGui as Gui
        from . import filletpm
        if Gui.Control.activeDialog():
            return False
        return bool(filletpm.open_page(vobj.Object))

    def unsetEdit(self, vobj, mode=0):
        return True

    def doubleClicked(self, vobj):
        import FreeCADGui as Gui
        from . import filletpm
        if not Gui.Control.activeDialog():
            filletpm.open_page(vobj.Object)
        return True

    def dumps(self):
        return None

    def loads(self, state):
        return None


def setup_new(obj):
    SetbackFilletFeature(obj)
    obj.BossesReachDown = True
    if App.GuiUp:
        SetbackFilletView(obj.ViewObject)
    return obj


def new(body, name="Fillet"):
    label = None
    try:
        from . import naming
        label = naming.next_label(body.Document, "Fillet")
    except Exception as _fw_err:
        _fw_log("setbackfillet.py:617", _fw_err)
    obj = body.newObject(TYPE, name)
    setup_new(obj)
    use_piece(obj)
    if label:
        obj.Label = label
    return obj
