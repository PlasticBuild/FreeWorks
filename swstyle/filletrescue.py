# SPDX-License-Identifier: LGPL-2.1-or-later
"""Where OpenCascade refuses a fillet that SolidWorks makes, the other ways FreeWorks tries.

SolidWorks rounds some edge sets that OpenCascade's fillet refuses ("BRep_API: command not
done"). Before it gives up, a FreeWorks fillet tries, in turn:

- Overflow (Overflow type Default): a fillet wider than the face beside it. SolidWorks' Default
  picks Keep surface or Keep edge by itself (Keep edge beside a face that is too narrow all along
  the edge: measured, inside and outside); here the overflowing edges are made by the profile
  fillet (conicfillet.py) with Keep edge, then Keep surface (the other way round where the face
  is not as narrow all along, or its far edge is picked too), the other edges by OpenCascade's
  own fillet.
- Corners: where three or more of the edges meet at one vertex (a pyramid's apex, a cross of
  ribs), the corner is cut back a little way along each edge, the edges are rounded up to the
  cut, and the corner is closed by a patch tangent to the fillets round it (a setback corner,
  as SolidWorks' own vertex blend).

rescue(shape, pairs) returns (shape, how) or raises RuntimeError. pairs: [(1-based edge index
in shape, radius)].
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

import FreeCAD as App

from . import arcfillet

V = App.Vector
last = []       # (how, picked edge count) of the last rescues, for the checks
_told = []      # the last solid, {hash of an edge: (the edge, what convex said)}


def convex(shape, edge):
    """True for an outside edge (the material between its faces less than half round), False for
    an inside one, None when it cannot tell: three points along the edge, each probed a little way
    into the wedge between the faces at two distances, must all agree."""
    try:
        if not _told or not _told[0].isSame(shape):
            _told[:] = shape, {}
        known = _told[1].get(edge.hashCode())       # it takes 20 ms, and a round that is hard to make asks for each edge many times
        if known is None or not known[0].isSame(edge):
            known = _told[1][edge.hashCode()] = edge, _convex(shape, edge)
        return known[1]
    except Exception:
        return None


def _convex(shape, edge):
    import Part
    try:
        faces = shape.ancestorsOfType(edge, Part.Face)
        if len(faces) != 2:
            return None
        votes = set()
        size = max(edge.Length, 1e-6)
        for k in (0.25, 0.5, 0.75):
            t0 = edge.FirstParameter + (edge.LastParameter - edge.FirstParameter) * k
            p = edge.valueAt(t0)
            t = edge.tangentAt(t0)
            way = V(0, 0, 0)
            for f in faces:
                n = f.normalAt(*f.Surface.parameter(p))
                d = n.cross(t)
                d.normalize()
                if f.distToShape(Part.Vertex(p + d * 1e-3))[0] > 1e-5:
                    # FreeCAD measures with the box of a shown face's picture, which cuts curves short: then neither side is on it
                    if f.distToShape(Part.Vertex(p - d * 1e-3))[0] <= 1e-5 or \
                            f.copy().distToShape(Part.Vertex(p + d * 1e-3))[0] > 1e-5:
                        d = d * -1
                way = way + d
            if way.Length < 1e-6:
                return None         # (nearly) flat or folded back: no telling
            way.normalize()
            for reach in (1e-3, min(1e-2, 0.01 * size)):
                votes.add(bool(shape.isInside(p + way * reach, 1e-7, True)))
        return votes.pop() if len(votes) == 1 else None
    except Exception:
        return None


def _outer(solid):
    """The outside of the solid. A broken one can have none for OpenCascade: FreeCAD's OuterShell then throws past Python."""
    return max(solid.Shells, key=lambda s: abs(s.Volume))


def _hollows(shape):
    """The shells of the closed hollows inside shape's solids."""
    if shape.countElement("Shell") <= shape.countElement("Solid"):
        return []
    return [s for solid in shape.Solids if len(solid.Shells) > 1 for s in solid.Shells if not s.isSame(_outer(solid))]


def fills_hollow(base, out):
    """True when a fillet or chamfer ran into a closed hollow of base: OpenCascade then leaves the hollow out, or keeps it where
    it crosses the new faces or lies outside them, and calls the solid valid."""
    import Part
    before = len(_hollows(base))
    if not before:
        return False
    if len(_hollows(out)) < before:
        return True
    for solid in out.Solids:
        if len(solid.Shells) < 2:
            continue
        outer = _outer(solid)
        for hollow in solid.Shells:
            if hollow.isSame(outer):
                continue
            box = hollow.BoundBox
            near = [f for f in outer.Faces if f.BoundBox.intersect(box)]
            if any(f.distToShape(hollow)[0] < 1e-7 for f in near) or \
                    not Part.Solid(outer).isInside(hollow.Vertexes[0].Point, 1e-7, True):
                return True
    return False


def by_hollow(shape, pairs):
    from . import multiradius

    def make(plain, edges):
        return multiradius.multi_fillet(plain, [(next(k for k, g in enumerate(plain.Edges, 1) if g.isSame(e)), r)
                                                for e, (_i, r) in zip(edges, pairs)])
    out = over_hollow(shape, [shape.Edges[i - 1] for i, _r in pairs], make)
    return out and (out, "hollow")


def over_hollow(shape, edges, make):
    """make(shape, edges) as if the closed hollows it runs into were not there; they are cut out again after it."""
    import Part
    hollows = _hollows(shape)
    if not hollows or len(shape.Solids) != 1:
        return None
    plain = Part.Solid(_outer(shape.Solids[0]))
    if not all(any(g.isSame(e) for g in plain.Edges) for e in edges):
        return None             # an edge of the hollow itself
    tools = [Part.Solid(s) for s in hollows]
    for tool in tools:
        if tool.Volume < 0:
            tool.reverse()
    out = make(plain, edges).cut(tools)
    if not out.isValid() or len(out.Solids) != 1:
        return None
    return out.Solids[0]


def plausible(base, out, edges):
    """False when a fillet or chamfer on edges that meet three or more at a corner, all outside
    ones, came back adding
    material (or on inside ones, taking it away): OpenCascade has "made" such a one round a
    pyramid's apex, bulging past it. The quick test (volume and box) flags a result; the material
    added (taken) confirms it. False too when it filled a closed hollow."""
    if fills_hollow(base, out):
        return False
    # only where three or more of the edges meet at a corner: that is where OpenCascade comes back
    # wrong; elsewhere (an alloy wheel's hub circles) an edge's kind is not worth the risk
    ends = {}
    for e in edges:
        for v in e.Vertexes:
            key = tuple(round(c, 6) for c in v.Point)
            ends[key] = ends.get(key, 0) + 1
    if not ends or max(ends.values()) < 3:
        return True
    kinds = set(convex(base, e) for e in edges)
    if kinds == {True}:
        try:        # tight boxes: a round's BoundBox reaches out to its poles
            bb, ob = base.optimalBoundingBox(False), out.optimalBoundingBox(False)   # not a display mesh
        except Exception:
            bb, ob = base.BoundBox, out.BoundBox
        grown = (ob.XMin < bb.XMin - 1e-4 or ob.YMin < bb.YMin - 1e-4 or ob.ZMin < bb.ZMin - 1e-4 or
                 ob.XMax > bb.XMax + 1e-4 or ob.YMax > bb.YMax + 1e-4 or ob.ZMax > bb.ZMax + 1e-4)
        flagged = grown or out.Volume > base.Volume * (1 + 1e-9) + 1e-9
    elif kinds == {False}:
        flagged = out.Volume < base.Volume * (1 - 1e-9) - 1e-9
    else:
        return True
    if not flagged:
        return True
    try:        # a round on outside edges never adds material, on inside ones never takes any
        tol = 1e-6 * max(base.Volume, 1.0)
        if kinds == {True}:
            return out.cut(base).Volume <= tol
        return base.cut(out).Volume <= tol
    except Exception:
        return True


def changed_faces(out, before):
    """The faces of out that are not faces of before."""
    old = {f.hashCode() for f in before.Faces}
    return [f for f in out.Faces if f.hashCode() not in old]


def whole(shape):
    """isValid(), and when that says no, of a copy: FreeCAD also checks the mesh a shape got on the screen, and then a
    right one can read as broken. A copy has no mesh."""
    return shape.isValid() or shape.copy().isValid()


def sound(out, before):
    """The faces the fillet or chamfer made or changed pass OpenCascade's check (all of them: 0.3 s on 400 faces). A plate's
    side with hundreds of holes is left out: it takes seconds, and the small faces beside it show a break too."""
    return not out.isNull() and all(whole(f) for f in changed_faces(out, before) if len(f.Edges) <= 400)


def tolerances(shape):
    """The tolerances of shape's vertices, edges and faces, for put_back. FreeCAD's own Fillet and Chamfer cut them all down
    to 1e-7 when the result is broken, also on the parts it shares with the steps before it, and then those are broken too."""
    import Part
    return [(s, t, kind) for kind, subs in ((Part.Vertex, shape.Vertexes), (Part.Edge, shape.Edges), (Part.Face, shape.Faces))
            for s in subs for t in (s.getTolerance(0, kind),) if t > 1e-7]


def put_back(held):
    for s, t, kind in held:
        s.fixTolerance(t, kind)


def at_round_corner(shape, edges):
    """An edge runs into the corner line of two roundings (see repaired)."""
    import Part
    if len(edges) > 12:
        return False
    own = {f.hashCode() for e in edges for f in shape.ancestorsOfType(e, Part.Face)}
    ends = {v.hashCode(): v for e in edges for v in e.Vertexes}
    return any(sum(f.hashCode() not in own and type(f.Surface).__name__ != "Plane" for f in shape.ancestorsOfType(v, Part.Face)) > 1
               for v in ends.values())


def breaks(shape, edges, r):
    """OpenCascade's fillet of these edges comes out broken, tried on a copy: FreeCAD's own Fillet cuts down the tolerances
    of a broken result, also on the faces it shares with the steps before it, and those then fail too."""
    if not at_round_corner(shape, edges):
        return False
    copy = shape.copy()
    along = copy.Edges
    picked = [along[shape.findSubShape(e)[1] - 1] for e in edges]
    try:
        return not sound(arcfillet.make(copy, r, picked), copy) and whole(copy)      # an imported part can be faulty itself
    except Exception:
        return False            # refused: FreeCAD's own says so


def repaired(out, before):
    """out, or when it is broken: out without the edges of before that OpenCascade's fillet left in the outline of a
    face. It does so where a new round runs into the corner of two older, larger ones: the old corner line
    stays behind, the faces do not close, and the solid grows instead of getting smaller."""
    from . import seamturn
    across = not out.isNull() and seamturn.enabled()
    if across and seamturn.loose(out, before):
        raise RuntimeError("refused")       # rescue tries it with the round face started elsewhere
    try:
        if out.isNull() or out.isValid():
            return out
        if across and seamturn.mended(out, before):
            return out
        old, extra = {}, []
        for e in before.Edges:
            old.setdefault(e.hashCode(), []).append(e)
        for face in changed_faces(out, before):
            if face.isValid():
                continue
            for wire in face.Wires:
                ends = {}
                for e in wire.Edges:
                    for v in e.Vertexes:
                        ends[v.hashCode()] = ends.get(v.hashCode(), 0) + (2 if e.isClosed() else 1)
                extra += [e for e in wire.Edges if any(ends[v.hashCode()] == 1 for v in e.Vertexes)
                          and any(e.isSame(o) for o in old.get(e.hashCode(), ()))]
        if not extra:
            return out
        fixed = out.removeShape(extra)
        fixed = (fixed.Solids[0] if len(fixed.Solids) == 1 else fixed).copy()
        fixed.fix(1e-7, 1e-7, 1e-3)
        return fixed if fixed.isValid() and len(fixed.Solids) == len(out.Solids) else out
    except Exception as _fw_err:
        _fw_log("filletrescue.py:repaired", _fw_err)
        return out


def _plain_fillet(shape, pairs):
    from . import multiradius
    return multiradius.per_edge(shape, "Fillet", [(i, r, r) for i, r in pairs])


def _overflowing(shape, pairs):
    import Part
    from . import conicfillet
    out = []
    for i, r in pairs:
        e = shape.Edges[i - 1]
        faces = shape.ancestorsOfType(e, Part.Face)
        if len(faces) != 2 or e.Curve.__class__.__name__ not in ("Line", "LineSegment"):
            continue
        if any(f.Surface.__class__.__name__ != "Plane" for f in faces):
            continue
        try:
            if conicfillet.overflows(shape, e, faces, r, r, r):
                out.append((i, r))
        except Exception:
            continue
    return out


def _in_the_way(shape, i, r):
    """True for an outside edge with a pocket, a slot or a boss near it, where the faces are wider beside that."""
    import Part
    from . import conicfillet
    e = shape.Edges[i - 1]
    return convex(shape, e) is True and conicfillet.widest(e, shape.ancestorsOfType(e, Part.Face), r) is not None


def _beside_a_cut(shape, i, r):
    """_in_the_way for any edge, also where the cut lies between the lines that _overflowing measures along."""
    from . import conicfillet
    return conicfillet.supported(shape, [shape.Edges[i - 1]]) and _in_the_way(shape, i, r)


def _run(shape, start, picked):
    """The edges that are rounded in one go with start: tangent ones, and picked ones that meet it at a corner of two.
    None where three picked ones meet, or one that this round cannot be made on."""
    from . import roundprofile
    out = list(start)
    for edge in out:                    # grows on the way
        if not roundprofile.can(shape, edge):
            return None
        there = roundprofile.run_on(shape, [edge])
        for v in edge.Vertexes:
            meets = [e for e in picked if not e.isSame(edge) and any(w.isSame(v) for w in e.Vertexes)]
            if len(meets) > 1:
                return None
            there += meets
        out += [e for k, e in enumerate(there) if not any(e.isSame(x) for x in out + there[:k])]
    return out


def by_cuts(shape, pairs):
    """Outside edges with a pocket, a slot or a boss in the way of the round: it is made as if that were not there. The cut
    stays in it, a boss reaches down to it."""
    from . import conicfillet, multiradius, roundprofile
    available = shape.Edges
    beside = [p for p in pairs if _beside_a_cut(shape, *p)]
    if not beside or any(p not in beside for p in _overflowing(shape, pairs)):
        return None
    runs, rest = [], list(pairs)
    while beside:
        i, r = beside[0]
        run = _run(shape, [available[i - 1]], [available[k - 1] for k, _r in pairs])
        if run is None:
            return None
        numbers = [shape.findSubShape(e)[1] for e in run]
        if any(size != r for k, size in rest if k in numbers):
            return None
        rest = [p for p in rest if p[0] not in numbers]
        beside = [p for p in beside if p[0] not in numbers]
        runs.append([(k, r) for k in numbers])
    out = _plain_fillet(shape, rest) if rest else shape
    for run in runs:
        now = _again(out, shape, run)
        if now is None:
            return None
        edges, r = [out.Edges[k - 1] for k, _r in now], run[0][1]
        bosses = [b for e in edges if conicfillet.supported(out, [e]) for b in conicfillet.stands_on(out, e, r)]
        rounded = conicfillet.conic_fillet(out, edges, r, r, "Arc", 0.5, 1.0, r, False, 0.0, "Default",
                                           () if conicfillet.supported(out, edges) else roundprofile.sides(out, edges))
        out = conicfillet.reach_down(out, rounded, bosses) if bosses else rounded
    if not out.isValid() or len(out.Solids) != 1 or \
            any(multiradius._find(out, multiradius._mid(available[k - 1])) is not None for run in runs for k, _r in run):
        return None
    return out, "cuts"


def over_cuts(shape, pairs):
    """by_cuts' shape, or None where it does not apply or does not come out."""
    try:
        got = by_cuts(shape, pairs)
    except Exception as err:
        _fw_log("filletrescue.py:cuts", err)
        return None
    return got[0] if got is not None and plausible(shape, got[0], [shape.Edges[i - 1] for i, r in pairs]) else None


def _again(shape, old, pairs):
    """pairs found again on shape by their edges' middles (a round trims an edge, never moves its
    middle), or None when one is lost."""
    from . import multiradius
    out = []
    for i, r in pairs:
        j = multiradius._find(shape, multiradius._mid(old.Edges[i - 1]))
        if j is None:
            return None
        out.append((j, r))
    return out


def _in_one_go(shape, over, rest):
    """The other picked edges that meet an overflowing one at a corner of two, or lead to one that does: rounded first, they
    would shorten it, and its round would stop with a step. [] unless they are straight and all have one radius."""
    kinds = ("Line", "LineSegment")
    found, todo = [], list(over)
    while todo:
        i, r = todo.pop()
        for v in shape.Edges[i - 1].Vertexes:
            there = [p for p in over + rest if p[0] != i and any(w.isSame(v) for w in shape.Edges[p[0] - 1].Vertexes)]
            if len(there) > 1:
                return []       # three rounds meet in a ball there
            for p in there:
                if p in found or p in over:
                    continue
                if p[1] != r or type(shape.Edges[p[0] - 1].Curve).__name__ not in kinds:
                    return []
                found.append(p)
                todo.append(p)
    return found


def _stops(shape, over, picked):
    """Where an overflowing edge runs on round a corner that was not picked. FreeCAD's own fillet goes on there; the one made
    for an overflowing edge does not."""
    known = {e.hashCode() for e in picked}
    out = []
    for i, _r in over:
        edge = shape.Edges[i - 1]
        out += [v.Point for v in edge.Vertexes
                if any(o.hashCode() not in known for o in arcfillet._next(shape, edge, v, arcfillet.SMOOTH))]
    return out


def runs_into_corner(shape, pairs):
    """Would by_overflow stop at a corner too tight for the radius? pairs are (edge, radius). SolidWorks makes no such fillet
    (measured: 30 mm on a 20 mm face, into a corner of 5)."""
    from . import seamturn
    picked = [e for e, _r in pairs]
    return any(_stops(shape, [(i, r)], picked) and seamturn._tight_corner(shape, [shape.Edges[i - 1]], r)
               for i, r in _overflowing(shape, [(shape.findSubShape(e)[1], r) for e, r in pairs]))


def _say_stops(shape, over, pairs, _said=set()):
    for p in _stops(shape, over, [shape.Edges[i - 1] for i, _r in pairs]):
        text = "A fillet wider than the face beside it ends at (%.2f, %.2f, %.2f): it does not go on round the corner.\n" % tuple(p)
        if text not in _said:       # once, not at every rebuild and preview
            _said.add(text)
            App.Console.PrintWarning(text)


def by_overflow(shape, pairs):
    import Part
    from . import conicfillet, multiradius
    over = _overflowing(shape, pairs)
    if not over or any(_in_the_way(shape, i, r) for i, r in over):
        return None         # squeezed up to a pocket's wall the round came out far too small, and nothing said so
    rest = [p for p in pairs if p not in over]
    held = set()
    for i, r in over:
        e = shape.Edges[i - 1]
        faces = shape.ancestorsOfType(e, Part.Face)
        if conicfillet.held_all_along(e, faces, r) and not conicfillet.shares_face(
                shape, e, faces, [shape.Edges[j - 1] for j, _r in pairs]):
            held.add(i)
    groups = sorted({(r, i in held) for i, r in over}, reverse=True)      # one radius and one sort of edge at a time
    joined = _in_one_go(shape, over, rest)
    if len({(p[1], p[0] in held) for p in over}) > 1:
        joined = []             # not one round for all
    for kind, inside in (("Keep surface", "Keep edge"), ("Keep edge", "Keep surface")):
        for along in ([joined, []] if joined else [[]]):
            try:
                cur = shape
                if rest and not along:
                    cur = _plain_fillet(shape, rest)
                if _again(cur, shape, over + along) is None:
                    continue
                for r, filled in groups:
                    k = _again(cur, shape, [p for p in over if (p[1], p[0] in held) == (r, filled)] + along)
                    cur = conicfillet.conic_fillet(cur, [cur.Edges[x - 1] for x, _r in k], r, r, "Circular",
                                                   0.5, 1.0, r, False, 0.0, inside if filled else kind)
                after = [p for p in rest if along and p not in along]
                if after:
                    cur = _plain_fillet(cur, _again(cur, shape, after))
                rounded = all(multiradius._find(cur, multiradius._mid(shape.Edges[i - 1])) is None for i, _r in over + along)
                if cur.isValid() and len(cur.Solids) == 1 and rounded:     # the picked edges really rounded
                    _say_stops(shape, over, pairs)
                    return cur, "overflow " + (inside if held else kind)
            except conicfillet.ProfileLost:
                if along:
                    continue
                # Do not silently squeeze a completely lost constant-radius arc
                # to a different size. Explicit Keep edge is still available.
                return None
            except Exception:
                continue
    return None


def _corners(shape, pairs):
    """Vertices where three or more of the picked edges meet: (vertex, its edges)."""
    from . import setbackfillet
    picked = [shape.Edges[i - 1] for i, r in pairs]
    out = []
    for v in shape.Vertexes:
        at = setbackfillet.vertex_edges(shape, v)
        mine = [e for e in at if any(e.isSame(p) for p in picked)]
        if len(mine) >= 3:
            out.append((v, at))
    return out


def by_corners(shape, pairs):
    from . import setbackfillet
    corners = _corners(shape, pairs)
    if not corners:
        return None
    radius = max(r for i, r in pairs)
    for k in (2.0, 3.0, 1.5):
        try:
            cut = shape
            plan = []
            for v, at in corners:
                s = min(k * radius, 0.4 * min(e.Length for e in at))
                if s <= radius:
                    raise RuntimeError("edges too short")
                dirs = [setbackfillet._away(e, v) for e in at]
                plan.append((v, dirs, [s] * len(at)))
                cut = cut.cut(setbackfillet._corner_region(v, dirs, [s] * len(at)))
                if len(cut.Solids) == 1:
                    cut = cut.Solids[0]
            found = _again(cut, shape, pairs)
            if found is None:
                continue
            cur = _plain_fillet(cut, found)
            for v, dirs, dists in plan:
                cur = setbackfillet.setback_corner(cur, v, dirs, dists)
            if cur.isValid() and len(cur.Solids) == 1:
                return cur, "corners"
        except Exception:
            continue
    return None


def by_seam(shape, pairs):
    """OpenCascade refuses some fillets only for the side on which a round face beside them starts (seamturn.py)."""
    from . import multiradius, seamturn

    def make(new, edges):
        if len({r for i, r in pairs}) == 1:
            return arcfillet.make(new, pairs[0][1], edges)
        return multiradius.per_edge(new, "Fillet", [(new.findSubShape(e)[1], r, r) for e, (i, r) in zip(edges, pairs)])
    available = shape.Edges
    out = seamturn.attempt(shape, [available[i - 1] for i, r in pairs], make)
    return None if out is None else (out.Solids[0], "seam")


def rescue(shape, pairs):
    for way in (by_hollow, by_overflow, by_cuts, by_corners, by_seam):
        try:
            got = way(shape, pairs)
        except Exception:
            got = None
        if got is not None:
            if got[1] != "hollow" and not plausible(shape, got[0], [shape.Edges[i - 1] for i, r in pairs]):
                continue
            last.append((got[1], len(pairs)))
            del last[:-20]
            return got
    raise RuntimeError("The fillet could not be made at these sizes: try smaller ones.")


def constant(base, edges, r, keep=True):
    """One radius on edges of base the SolidWorks way: OpenCascade's own fillet first; where it
    refuses (or comes back wrong), a feature in its reach taken off and put back (Keep features)
    or left off, then the rescues above, then a few edges at a time."""
    from . import multiradius, setbackfillet
    try:
        out = repaired(arcfillet.make(base, r, edges), base)
        if out.isValid() and len(out.Solids) == 1 and plausible(base, out, edges):
            return out.Solids[0]
    except Exception as _fw_err:
        _fw_log("filletrescue.py:246", _fw_err)
    pairs = [(next(i for i, g in enumerate(base.Edges, 1) if g.isSame(e)), r) for e in edges]
    try:
        if keep:
            got = setbackfillet.keep_features(base, pairs, [], False, [], None)
            if got is not None:
                return got
        else:
            clean, new_pairs, _s = setbackfillet._clean(base, pairs, [])
            if clean is not base:
                return multiradius.multi_fillet(clean, new_pairs)
    except Exception as _fw_err:
        _fw_log("filletrescue.py:258", _fw_err)
    try:
        return multiradius.multi_fillet(base, pairs)
    except RuntimeError:
        if len(pairs) < 2:
            raise
    return multiradius.in_passes(base, pairs)[0]
