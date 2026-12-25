# SPDX-License-Identifier: LGPL-2.1-or-later
"""The geometry behind SolidWorks' Trim Entities options that FreeCAD's Trim lacks.

FreeCAD's Trim removes the piece of an entity between the two intersections around the
click. SolidWorks' Trim PropertyManager has more:

- Keep trimmed entities as construction geometry: the piece stays, as construction.
- Corner: two entities are extended or trimmed until they meet at their (virtual) corner.
- Trim away inside: with two bounding entities picked, the part of an entity between them goes.
- Trim away outside: the part between them stays and the rest goes.

Each works on the sketch's own geometry with FreeCAD's split (the constraints at the ends
move with the pieces), so a piece is first made an entity of its own and then deleted or
turned into construction. Each call is one Undo step.
"""
import itertools
import math

import FreeCAD as App
import Part
import Sketcher

TOL = 1e-6
CLOSED = ("Circle", "Ellipse")
SPLITTABLE = ("LineSegment", "ArcOfCircle", "Circle", "ArcOfEllipse", "Ellipse", "ArcOfParabola",
              "ArcOfHyperbola", "BSplineCurve")


# ---------------------------------------------------------------- curve parameters
def _type(g):
    return type(g).__name__


def closed(g):
    return _type(g) in CLOSED


def bounds(g):
    return g.FirstParameter, g.LastParameter


def period(g):
    return g.LastParameter - g.FirstParameter if closed(g) else None


def param(g, point):
    """The curve parameter of point, inside the entity's own parameter range."""
    u = g.parameter(App.Vector(point.x, point.y, 0))
    first, last = bounds(g)
    if _type(g) in ("ArcOfCircle", "Circle", "ArcOfEllipse", "Ellipse"):
        while u < first - TOL:
            u += 2 * math.pi
        while u > last + TOL and u - 2 * math.pi >= first - TOL:
            u -= 2 * math.pi
    return u


def point(g, u):
    p = g.value(u)
    return App.Vector(p.x, p.y, 0)


# ---------------------------------------------------------------- where entities meet
def meets(sketch, gid, others):
    """Points where entity gid meets the entities others (ids), as [(param, other)]."""
    geos = sketch.Geometry
    g = geos[gid]
    edge = g.toShape()
    out = []
    for j in others:
        if j == gid or j < 0 or j >= len(geos):
            continue
        try:
            sec = edge.section(geos[j].toShape())
        except Exception:
            continue
        for v in sec.Vertexes:
            out.append((param(g, v.Point), j))
    out.sort()
    uniq = []
    for u, j in out:
        if not uniq or abs(u - uniq[-1][0]) > TOL:
            uniq.append((u, j))
    return uniq


def cutters(sketch, gid, skip_construction=False):
    """The entities that cut gid: every other one that somebody drew, without construction geometry if asked."""
    from .fwsketch import unseen
    skip = unseen.ids(sketch)
    return [j for j in range(len(sketch.Geometry))
            if j != gid and j not in skip and not (skip_construction and sketch.getConstruction(j))]


def cuts(sketch, gid, others):
    """Parameters inside the entity where others cut it (its own ends are not cuts)."""
    g = sketch.Geometry[gid]
    first, last = bounds(g)
    us = [u for u, _j in meets(sketch, gid, others)]
    if closed(g):
        return us
    return [u for u in us if first + TOL < u < last - TOL]


def piece(g, us, u):
    """(lo, hi) of the piece of g around parameter u between the cuts us; None when the
    piece is the whole entity (no cut, or a closed curve cut once at most)."""
    first, last = bounds(g)
    if closed(g):
        if len(us) < 2:
            return None if not us else (us[0], us[0] + period(g))
        below = [c for c in us if c <= u]
        lo = below[-1] if below else us[-1] - period(g)
        above = [c for c in us if c > u]
        hi = above[0] if above else us[0] + period(g)
        return lo, hi
    lo = max([c for c in us if c < u] or [first])
    hi = min([c for c in us if c > u] or [last])
    if lo <= first + TOL and hi >= last - TOL:
        return None
    return lo, hi


# ---------------------------------------------------------------- making a piece its own entity
def split_at(sketch, gid, at):
    """Split entity gid at the point at. Returns the index of the new piece, None when there is none (a closed curve
    opens there). A spline's pieces keep its points, so the points' own indexes can change."""
    from .fwsketch import unseen
    known = {sketch.getGeometryId(i) for i in range(sketch.GeometryCount)}
    unseen.cut(sketch, gid, lambda geo: _split_at(sketch, geo, at))
    skip = unseen.ids(sketch)
    return next((i for i, g in enumerate(sketch.Geometry) if sketch.getGeometryId(i) not in known and i not in skip
                 and not isinstance(g, Part.Point)), None)


def _split_at(sketch, gid, at):
    """Split without letting a reversed arc's new joint move its outside ends."""
    next_id = sketch.GeometryCount
    result = sketch.split(gid, at)
    if sketch.GeometryCount != next_id + 1:
        return result
    # Most splits are forward. Avoid copying the entire sketch on that path.
    if (sketch.getPoint(gid, 2) - sketch.getPoint(next_id, 1)).Length <= TOL:
        return result
    curves = sketch.Geometry
    if not all(isinstance(curves[j], (Part.ArcOfCircle, Part.ArcOfEllipse)) and curves[j].Axis.z < 0 for j in (gid, next_id)):
        return result
    # Sketcher numbers these arcs' endpoints opposite to curve parameter
    # order. Only intervene when the generated joint connects the far ends.
    links = sketch.Constraints
    joint = next((c for c in links if c.Type == "Coincident" and
                  (c.First, c.FirstPos, c.Second, c.SecondPos) == (gid, 2, next_id, 1)), None)
    if joint is None or (sketch.getPoint(gid, 1) - sketch.getPoint(next_id, 2)).Length > TOL:
        return result
    for c in links:
        if c is joint:
            c.FirstPos, c.SecondPos = 1, 2
            continue
        # Old endpoints stay at their original positions, on opposite pieces.
        for side in ("First", "Second", "Third"):
            index, pos = getattr(c, side), getattr(c, side + "Pos")
            if index == gid and pos == 1:
                setattr(c, side, next_id)
            elif index == next_id and pos == 2:
                setattr(c, side, gid)
    sketch.Constraints = links
    return result


def _at(sketch, lasting):
    """The index the entity with that lasting id has now, None when it's gone."""
    return next((i for i in range(sketch.GeometryCount) if sketch.getGeometryId(i) == lasting), None)


def isolate(sketch, gid, lo, hi):
    """Splits entity gid so that the piece lo..hi is an entity of its own.
    Returns (piece id, [ids of the other pieces])."""
    g = sketch.Geometry[gid]
    lo_at, hi_at = point(g, lo), point(g, hi)     # a split can renumber the parameters
    piece_id, others = sketch.getGeometryId(gid), []      # a split can renumber a spline's own points too

    def at():
        return _at(sketch, piece_id)

    def result():
        return at(), [i for i in range(sketch.GeometryCount) if sketch.getGeometryId(i) in others]

    if closed(g):
        whole = hi - lo >= period(g) - TOL
        split_at(sketch, gid, lo_at)                   # the circle opens at lo: gid is lo..lo+period
        if not whole:
            others.append(sketch.getGeometryId(split_at(sketch, at(), hi_at)))     # gid is lo..hi, the rest is new
        return result()
    first, last = bounds(g)
    if lo > first + TOL:
        new = sketch.getGeometryId(split_at(sketch, gid, lo_at))     # gid keeps first..lo, lo..last is new
        others.append(piece_id)
        piece_id = new
    g = sketch.Geometry[at()]
    if param(g, hi_at) < g.LastParameter - TOL:
        others.append(sketch.getGeometryId(split_at(sketch, at(), hi_at)))         # gid keeps lo..hi, hi..last is new
    return result()


def _drop(sketch, ids, construction):
    """Deletes the entities ids, or makes them construction. Returns the deleted ids."""
    if construction:
        for i in ids:
            if not sketch.getConstruction(i):
                sketch.setConstruction(i, True)
        return []
    ids = sorted(set(ids))
    if ids:
        sketch.delGeometries(ids)
    return ids


def _undo(sketch, label, change):
    doc = sketch.Document
    doc.openTransaction(label)
    try:
        result = change()
    except Exception:
        doc.abortTransaction()
        raise
    doc.commitTransaction()
    sketch.solve()
    return result


def shift(ids, deleted):
    """Ids after the entities deleted are gone (None for a deleted one)."""
    out = []
    for i in ids:
        if i is None or i in deleted:
            out.append(None)
        else:
            out.append(i - sum(1 for d in deleted if d < i))
    return out


# ---------------------------------------------------------------- SOLIDWORKS relations a trim leaves
GENERAL = "User parameter:BaseApp/Preferences/Mod/Sketcher/General"


def _switch(name):
    try:
        return App.ParamGet(GENERAL).GetBool(name, False)
    except Exception:
        return False


def keep_collinear_on():
    """A line trimmed in its middle: the pieces left stay Collinear, as SOLIDWORKS keeps them (the arcs of
    a trimmed circle stay Coradial, fwsketch/trim.coradial). On by default: Sketcher/General
    FwTrimKeepCollinear."""
    return _switch("FwTrimKeepCollinear")


def corner_arcs_on():
    """Corner takes arcs too (a line and an arc, two arcs), as SOLIDWORKS' Corner takes sketch entities,
    not only lines. On by default: Sketcher/General FwTrimCornerArcs."""
    return _switch("FwTrimCornerArcs")


def _on_line(a, b):
    """Line segment b lies on line segment a's line."""
    d = a.EndPoint - a.StartPoint
    if d.Length < TOL:
        return False
    n = App.Vector(-d.y, d.x, 0) * (1.0 / d.Length)
    return all(abs((q - a.StartPoint).dot(n)) < TOL for q in (b.StartPoint, b.EndPoint))


def _solid_lines_on(sketch, line):
    return [i for i, g in enumerate(sketch.Geometry)
            if _type(g) == "LineSegment" and not sketch.getConstruction(i) and _on_line(line, g)]


ORIENT = ("Horizontal", "Vertical")


def _bad(sketch):
    sketch.solve()
    return set(sketch.RedundantConstraints) | set(sketch.ConflictingConstraints) \
        | set(getattr(sketch, "PartiallyRedundantConstraints", []) or [])


def _key(g):
    return tuple(round(v, 6) for v in (g.StartPoint.x, g.StartPoint.y, g.EndPoint.x, g.EndPoint.y))


def others_on_line(sketch, gid):
    """Ends of the other solid lines already on gid's line (they are not pieces of a trim of gid)."""
    g = sketch.Geometry[gid]
    if _type(g) != "LineSegment":
        return set()
    return {_key(sketch.Geometry[i]) for i in _solid_lines_on(sketch, g) if i != gid}


def keep_collinear(sketch, line, others):
    """Ties the pieces a trim left of line (a copy of the line segment before the trim) Collinear. others:
    others_on_line() before the trim (other entities of the same line stay out). FreeCAD copies a
    Horizontal / Vertical / Angle of the trimmed line onto the new piece; the one on the new piece is
    taken out for the Collinear (the line keeps its own), so the sketch is not over-defined.
    Returns the Collinear relations added (FreeCAD: Tangent edge to edge)."""
    if _type(line) != "LineSegment" or not keep_collinear_on():
        return []
    d = line.EndPoint - line.StartPoint
    span = d.Length

    def inside(g):
        return all(-TOL <= (q - line.StartPoint).dot(d) / span <= span + TOL
                   for q in (g.StartPoint, g.EndPoint))
    pieces = [i for i in _solid_lines_on(sketch, line)
              if _key(sketch.Geometry[i]) not in others and inside(sketch.Geometry[i])]
    if len(pieces) < 2:
        return []
    pieces.sort(key=lambda i: (sketch.Geometry[i].StartPoint - line.StartPoint).dot(d))
    added = []
    for a, b in zip(pieces, pieces[1:]):
        if any(c.Type == "Tangent" and {c.First, c.Second} == {a, b} and c.FirstPos == 0 and c.SecondPos == 0
               for c in sketch.Constraints):
            continue
        # the orientation FreeCAD copied onto the later piece (the earlier one keeps its own)
        kinds_a = {(c.Type, round(c.Value, 9) if c.Type == "Angle" else None) for c in sketch.Constraints
                   if c.First == a and c.Second in (-2000, None) and c.Type in ORIENT + ("Angle",)}
        copies = [k for k, c in enumerate(sketch.Constraints)
                  if c.First == b and c.Second in (-2000, None) and c.Type in ORIENT + ("Angle",)
                  and (c.Type, round(c.Value, 9) if c.Type == "Angle" else None) in kinds_a]
        kept = [sketch.Constraints[k] for k in copies]
        for k in sorted(copies, reverse=True):
            sketch.delConstraint(k)
        k = sketch.addConstraint(Sketcher.Constraint("Tangent", a, b))
        if k + 1 in _bad(sketch):
            sketch.delConstraint(k)             # already held collinear another way: nothing to add
            for c in kept:
                sketch.addConstraint(c)
            continue
        added.append(k)
    return added


# ---------------------------------------------------------------- the trims
def trim_native(sketch, gid, picked, before=None):
    """Run inside the caller's transaction, before the first solve."""
    from .fwsketch import unseen
    if sketch.Geometry[gid].TypeId != "Part::GeomArcOfEllipse":
        length, others = sketch.Geometry[gid].length(), {sketch.getGeometryId(i) for i in range(sketch.GeometryCount) if i != gid}
        out = unseen.cut(sketch, gid, lambda geo: _trim_native(sketch, geo, picked, before))
        _drop_specks(sketch, others, length)
        return out
    known = {sketch.getGeometryId(i) for i in range(sketch.GeometryCount) if i != gid}
    if not _trim_part_ellipse(sketch, gid, picked):
        unseen.cut(sketch, gid, lambda geo: _trim_native(sketch, geo, picked, before))
    one_ellipse(sketch, known)


def _drop_specks(sketch, others, length):
    """A curve that only touches the others at its ends (a fillet's arc) goes whole. FreeCAD's trim() finds the touching
    places a hair beside the ends and leaves a piece of 0.000001 mm at each: the sketch can't be solved with them.
    others: the ids of the curves that were not trimmed; length: how long the trimmed curve was."""
    specks = [i for i, g in enumerate(sketch.Geometry) if sketch.getGeometryId(i) not in others
              and hasattr(g, "length") and g.length() < 1e-4 * min(1.0, length)]
    if specks:
        sketch.delGeometries(specks)


def _turned(ellipse, p):
    """The parameter of the point p along part of an ellipse, from its start up. Geom's parameter() names another place
    now and then."""
    d = p - ellipse.Location
    c, s = math.cos(ellipse.AngleXU), math.sin(ellipse.AngleXU)
    u = math.atan2((d.y * c - d.x * s) / ellipse.MinorRadius, (d.x * c + d.y * s) / ellipse.MajorRadius)
    start = ellipse.FirstParameter
    return start + (u - start + TOL) % (2.0 * math.pi) - TOL


def _trim_part_ellipse(sketch, gid, picked):
    """Trims part of an ellipse: FreeCAD's trim() took a piece too many about once in a hundred. The piece between the
    cuts beside picked goes, the new ends are tied to what cut them. False when nothing cuts it (it goes whole then)."""
    from . import geomkeep
    from .fwsketch import unseen
    curves = sketch.Geometry
    g = curves[gid]
    if g.Axis.z < 0:
        return False
    first, last = g.FirstParameter, g.LastParameter
    skip = unseen.ids(sketch)
    others = [(i, h) for i, h in enumerate(curves) if i != gid and i not in skip and not isinstance(h, Part.Point)]
    others += [(-k - 1, h) for k, h in enumerate(sketch.ExternalGeo) if k >= 2 and not isinstance(h, Part.Point)]
    cuts = []
    for i, h in others:
        try:
            points = g.intersect(h)
        except Exception:
            continue
        for q in points:
            q = App.Vector(q.X, q.Y, 0) if hasattr(q, "X") else App.Vector(q.x, q.y, 0)
            u = _turned(g, q)
            if first + TOL < u < last - TOL:
                cuts.append((u, i, q))
    if not cuts:
        return False
    at = _turned(g, App.Vector(picked.x, picked.y, 0))
    if at > last:                                       # beyond an end: the end nearer to it
        at = last if at - last < first + 2.0 * math.pi - at else first
    lo = max((c for c in cuts if c[0] <= at), key=lambda c: c[0], default=None)
    hi = min((c for c in cuts if c[0] > at), key=lambda c: c[0], default=None)
    piece = gid
    if lo is not None and hi is not None:
        piece = split_at(sketch, gid, lo[2])
        if piece is None:
            return False
        sketch.delConstraints([k for k, c in enumerate(sketch.Constraints) if {c.First, c.Second} == {gid, piece}
                               and c.Type in ("Coincident", "Equal", "Tangent")])
    ends = [(gid, 2, lo)] if lo is not None else []
    if hi is not None:
        ends.append((piece, 1, hi))
    geos = geomkeep.read(sketch)
    if lo is not None:
        geos[gid].setParameterRange(first, lo[0])
    if hi is not None:
        geos[piece].setParameterRange(hi[0], last)
    sketch.Geometry = geos
    if piece == gid:
        gone = (gid, ends[0][1])
        sketch.delConstraints([k for k, c in enumerate(sketch.Constraints)
                               if any((getattr(c, side), int(getattr(c, side + "Pos"))) == gone
                                      for side in ("First", "Second", "Third"))])
    for i, pos, (_u, j, q) in ends:
        corner = None
        if hasattr(dict(others)[j], "StartPoint"):
            corner = next((p for p in (1, 2) if (sketch.getPoint(j, p) - q).Length < TOL), None)
        sketch.addConstraint(Sketcher.Constraint("PointOnObject", i, pos, j) if corner is None else
                             Sketcher.Constraint("Coincident", i, pos, j, corner))
    return True


def one_ellipse(sketch, known):
    """The two pieces left of part of an ellipse cut in its middle stay parts of one ellipse. FreeCAD ties only their
    centers, so a size changed on one piece left the other as it was. known: the lasting ids of the other geometry."""
    pieces = [i for i, g in enumerate(sketch.Geometry) if g.TypeId == "Part::GeomArcOfEllipse" and sketch.getGeometryId(i) not in known]
    if len(pieces) != 2:
        return
    a, b = pieces
    cons = sketch.Constraints
    if any(c.Type == "Equal" and {c.First, c.Second} == {a, b} for c in cons):
        return
    # Ellipses around one center that share three points are the same ellipse (three numbers: two radii and an angle).
    # Of the four ends the three that say most, unless they lie nearly in one place or straight across.
    ellipse = sketch.Geometry[a]
    turned = {}
    for i, other in ((a, b), (b, a)):
        for pos in (1, 2):
            d = sketch.getPoint(i, pos) - ellipse.Location
            along = d.x * math.cos(ellipse.AngleXU) + d.y * math.sin(ellipse.AngleXU)
            across = d.y * math.cos(ellipse.AngleXU) - d.x * math.sin(ellipse.AngleXU)
            turned[(i, pos, other)] = math.atan2(across / ellipse.MinorRadius, along / ellipse.MajorRadius)

    def says(three):
        u, v, w = (turned[k] for k in three)
        return abs(math.sin(u - v) * math.sin(v - w) * math.sin(w - u))
    best = max(itertools.combinations(turned, 3), key=says)
    if says(best) > 0.01:
        links = [Sketcher.Constraint("PointOnObject", i, pos, other) for i, pos, other in best]
    else:
        links = [Sketcher.Constraint("Equal", a, b), Sketcher.Constraint("PointOnObject", b, 1, a)]
    if not any(c.Type == "Coincident" and {c.First, c.Second} == {a, b} and int(c.FirstPos) == int(c.SecondPos) == 3 for c in cons):
        links.append(Sketcher.Constraint("Coincident", a, 3, b, 3))
    ids = list(sketch.addConstraint(links))
    if sketch.solve() != 0 or sketch.RedundantConstraints:
        sketch.delConstraints(sorted(ids))
        sketch.solve()
        return
    sketch.setVirtualSpace(ids, True)           # like the other relations a tool needs for its own shape


def _trim_native(sketch, gid, picked, before=None):
    if before is None:
        before = sketch.Geometry[gid]
    if not isinstance(before, Part.ArcOfCircle) or before.Axis.z >= 0:
        return sketch.trim(gid, picked)
    # On reversed arcs FreeCAD 26.3 can attach the original outside end
    # to the cutter. Solving that relation pulls both the arc and cutter.
    count = sketch.GeometryCount
    ends = (before.StartPoint, before.EndPoint)
    anchors = []
    # Preserve the physical endpoint, including when the arc is the
    # second item in an end-to-end tangent or a point dimension.
    paired = ("Coincident", "Tangent", "Perpendicular", "Distance", "DistanceX", "DistanceY")
    bindings = {key.lstrip("."): expr for key, expr in sketch.ExpressionEngine}
    endpoints = {pos: sketch.getPoint(gid, pos) for pos in (1, 2)}
    for index, c in enumerate(sketch.Constraints):
        expression = None
        if c.Type in ("Distance", "DistanceX", "DistanceY"):
            path = "Constraints." + c.Name if c.Name else "Constraints[%d]" % index
            expression = bindings.get(path)
        if c.First == gid and c.Second == gid:
            continue
        if (c.Type == "PointOnObject" or c.Type in paired) and c.First == gid and c.FirstPos in (1, 2):
            anchors.append((c, endpoints[c.FirstPos], "First", "Second", expression))
        elif c.Type in paired and c.Second == gid and c.SecondPos in (1, 2):
            anchors.append((c, endpoints[c.SecondPos], "Second", "First", expression))
    previous = {c.Second for c, _, _, _, _ in anchors if c.Type == "PointOnObject"}
    result = sketch.trim(gid, picked)
    if sketch.GeometryCount < count:
        return result
    curves = sketch.Geometry
    constraints = sketch.Constraints
    changed = False
    for c in constraints:
        if (c.Type != "PointOnObject" or c.FirstPos not in (1, 2)
                or c.First not in (gid, count) or not 0 <= c.First < len(curves)
                or c.Second in previous or c.Name or not c.IsActive or not c.Driving):
            continue
        arc = curves[c.First]
        if not isinstance(arc, Part.ArcOfCircle) or arc.Axis.z >= 0:
            continue
        if 0 <= c.Second < count:
            cutter = curves[c.Second]
        elif c.Second <= -3 and -c.Second <= len(sketch.ExternalGeo):
            cutter = sketch.ExternalGeo[-c.Second - 1]
        else:
            continue
        old = sketch.getPoint(c.First, c.FirstPos)
        new = sketch.getPoint(c.First, 3 - c.FirstPos)
        if min((old - end).Length for end in ends) > TOL or min((new - end).Length for end in ends) <= TOL:
            continue
        edge = cutter.toShape()
        if edge.distToShape(Part.Vertex(old))[0] > TOL and edge.distToShape(Part.Vertex(new))[0] <= TOL:
            c.FirstPos = 3 - c.FirstPos
            changed = True
    # Native trim can also transfer a retained endpoint relation to the
    # wrong piece, or discard it when the opposite end is removed.
    restore = []

    def retained(point):
        return [(j, pos) for j in (gid, count) if j < len(curves)
                and isinstance(curves[j], Part.ArcOfCircle) for pos in (1, 2)
                if (sketch.getPoint(j, pos) - point).Length <= TOL]

    # A chord dimension can reference both ends of the original arc.
    # A split transfers them to distinct pieces in reverse index order.
    if len(curves) == count + 1:
        for c in constraints:
            if (c.Type not in ("Distance", "DistanceX", "DistanceY")
                    or {c.First, c.Second} != {gid, count}
                    or {c.FirstPos, c.SecondPos} != {1, 2}):
                continue
            first, second = retained(endpoints[c.FirstPos]), retained(endpoints[c.SecondPos])
            if len(first) == len(second) == 1 and first[0][0] != second[0][0]:
                c.First, c.FirstPos = first[0]
                c.Second, c.SecondPos = second[0]
                changed = True

    for original, point, side, other, expression in anchors:
        matches = retained(point)
        attached = [c for c in constraints if c.Type == original.Type and getattr(c, side) in (gid, count)
                    and getattr(c, other) == getattr(original, other)
                    and c.FirstPos == original.FirstPos and c.SecondPos == original.SecondPos]
        if not matches:
            # As in forward trim, an endpoint removed by the cut loses
            # its relation. Do not let it pull the new endpoint back.
            if len(attached) == 1 and changed:
                constraints.remove(attached[0])
            continue
        if len(matches) != 1 or len(attached) > 1:
            continue
        if attached and getattr(attached[0], side) == matches[0][0]:
            continue
        if not attached:
            # Native trim removed the live expression along with the retained
            # dimension. Bind it to the restored slot, which can have moved.
            if expression is not None:
                restore.append((original, expression))
            constraints.append(original)
        target = attached[0] if attached else original
        setattr(target, side, matches[0][0])
        setattr(target, side + "Pos", matches[0][1])
        changed = True
    if changed:
        # Commit all endpoint changes together. Solving between edits would
        # deform the second arc. Keep existing constraint order and names.
        sketch.Constraints = constraints
        for target, expression in restore:
            index = next(i for i, c in enumerate(constraints) if c is target)
            sketch.setExpression("Constraints[%d]" % index, expression)
    return result


def trim(sketch, gid, picked, construction=False, skip_construction=False):
    """Trims the piece of gid around the point picked (sketch coordinates) back to the closest
    intersections, as FreeCAD's Trim does; with construction the piece stays as construction.
    An entity nothing cuts goes whole (or turns construction whole). Returns the deleted ids."""
    def change():
        g = sketch.Geometry[gid]
        if not construction:
            before = g.copy()
            on_line = others_on_line(sketch, gid)
            trim_native(sketch, gid, App.Vector(picked.x, picked.y, 0), before)
            keep_collinear(sketch, before, on_line)
            return None
        span = piece(g, cuts(sketch, gid, cutters(sketch, gid, skip_construction)), param(g, picked))
        if span is None:
            return _drop(sketch, [gid], True)
        if _type(g) not in SPLITTABLE:
            raise ValueError("this kind of entity cannot be kept as construction")
        p, _rest = isolate(sketch, gid, *span)
        return _drop(sketch, [p], True)
    return _undo(sketch, "Trim", change)


def _bounded(sketch, gid, bounds_ids, picked):
    """(lo, hi, bound at lo, bound at hi) on gid between its crossings with the two bounding
    entities, nearest the pick."""
    g = sketch.Geometry[gid]
    u = param(g, picked)
    sides = []
    for b in bounds_ids:
        us = [c for c, _j in meets(sketch, gid, [b])]
        if not us:
            return None
        sides.append((min(us, key=lambda c: abs(c - u)), b))
    sides.sort()
    (lo, b_lo), (hi, b_hi) = sides
    return (lo, hi, b_lo, b_hi) if hi - lo > TOL else None


def _tie(sketch, gid, at, bound):
    """Ties the end of gid that sits at the point at to the bounding entity: Coincident with the
    bounding entity's own end when the cut is there, else on it (SolidWorks puts a relation on
    each end a Trim away inside/outside makes, as Trim to closest does)."""
    g = sketch.Geometry[gid]
    if not hasattr(g, "StartPoint") or closed(g):
        return
    if (sketch.getPoint(gid, 1) - at).Length < TOL:
        pos = 1
    elif (sketch.getPoint(gid, 2) - at).Length < TOL:
        pos = 2
    else:
        return
    b = sketch.Geometry[bound]
    if hasattr(b, "StartPoint") and not closed(b):
        for bpos in (1, 2):
            bp = sketch.getPoint(bound, bpos)
            if (bp - at).Length < 1e-6:
                sketch.addConstraint(Sketcher.Constraint("Coincident", gid, pos, bound, bpos))
                return
    sketch.addConstraint(Sketcher.Constraint("PointOnObject", gid, pos, bound))   # trimmodes-ties-1127


def trim_inside(sketch, gid, bounds_ids, picked, construction=False):
    """Trim away inside: the part of gid between the two bounding entities goes."""
    g = sketch.Geometry[gid]
    if closed(g):
        raise ValueError("Trim away inside works on open entities")
    span = _bounded(sketch, gid, bounds_ids, picked)
    if span is None:
        raise ValueError("The entity must cross both bounding entities")

    lo, hi, b_lo, b_hi = span
    lines = [sketch.getGeometryId(b_lo), sketch.getGeometryId(b_hi)]     # a cut spline renumbers what comes after it

    def change():
        at_lo, at_hi = point(g, lo), point(g, hi)
        before = g.copy()
        on_line = others_on_line(sketch, gid)
        p, rest = isolate(sketch, gid, lo, hi)
        b_lo, b_hi = (_at(sketch, i) for i in lines)
        for r in rest:                              # the pieces that stay end on the bounding entities
            for at, b in ((at_lo, b_lo), (at_hi, b_hi)):
                _tie(sketch, r, at, b)
        gone = _drop(sketch, [p], construction)
        if not construction:
            keep_collinear(sketch, before, on_line)
        return gone
    return _undo(sketch, "Trim", change)


def trim_outside(sketch, gid, bounds_ids, picked, construction=False):
    """Trim away outside: the part of gid between the two bounding entities stays."""
    g = sketch.Geometry[gid]
    if closed(g):
        raise ValueError("Trim away outside works on open entities")
    span = _bounded(sketch, gid, bounds_ids, picked)
    if span is None:
        raise ValueError("The entity must cross both bounding entities")

    lo, hi, b_lo, b_hi = span
    lines = [sketch.getGeometryId(b_lo), sketch.getGeometryId(b_hi)]     # a cut spline renumbers what comes after it

    def change():
        at_lo, at_hi = point(g, lo), point(g, hi)
        p, rest = isolate(sketch, gid, lo, hi)
        b_lo, b_hi = (_at(sketch, i) for i in lines)
        _tie(sketch, p, at_lo, b_lo)                # the piece that stays ends on the bounding entities
        _tie(sketch, p, at_hi, b_hi)
        return _drop(sketch, rest, construction)
    return _undo(sketch, "Trim", change)


def _line(g):
    return Part.Line(App.Vector(g.StartPoint.x, g.StartPoint.y, 0), App.Vector(g.EndPoint.x, g.EndPoint.y, 0))


def corner(sketch, first, first_pick, second, second_pick):
    """Corner: extends or trims two lines until they meet. Each keeps the end on the side
    where it was picked. The corner gets a Coincident relation."""
    geos = sketch.Geometry
    g1, g2 = geos[first], geos[second]
    if first != second and corner_arcs_on() and {_type(g1), _type(g2)} <= {"LineSegment", "ArcOfCircle"} \
            and "ArcOfCircle" in (_type(g1), _type(g2)):
        return corner_arcs(sketch, first, first_pick, second, second_pick)
    if first == second or _type(g1) != "LineSegment" or _type(g2) != "LineSegment":
        raise ValueError("Corner works on two lines")
    hits = _line(g1).intersect(_line(g2))
    if not hits:
        raise ValueError("The lines are parallel and have no corner")
    corner_point = App.Vector(hits[0].X, hits[0].Y, 0)

    def moved_end(g, picked):
        """The end (1 start, 2 end) that moves to the corner."""
        d = g.EndPoint - g.StartPoint
        at = (corner_point - g.StartPoint).dot(d)
        pick = (App.Vector(picked.x, picked.y, 0) - g.StartPoint).dot(d)
        return 2 if pick < at else 1

    ends = (moved_end(g1, first_pick), moved_end(g2, second_pick))

    def change():
        for gid, end in zip((first, second), ends):
            g = sketch.Geometry[gid]
            if (g.StartPoint if end == 1 else g.EndPoint).distanceToPoint(corner_point) > TOL:
                sketch.moveGeometry(gid, end, corner_point)
        already = any(c.Type == "Coincident" and {(c.First, c.FirstPos), (c.Second, c.SecondPos)}
                      == {(first, ends[0]), (second, ends[1])} for c in sketch.Constraints)
        if not already:
            sketch.addConstraint(Sketcher.Constraint("Coincident", first, ends[0], second, ends[1]))
        return []
    return _undo(sketch, "Trim", change)


# ---------------------------------------------------------------- Corner with arcs (FwTrimCornerArcs)
def _full(g):
    """The whole curve an entity lies on: an infinite line or the full circle."""
    if _type(g) == "LineSegment":
        return _line(g)
    return Part.Circle(App.Vector(g.Center.x, g.Center.y, 0), App.Vector(0, 0, 1), g.Radius)


def _ccw(a, b):
    """Counter-clockwise sweep from angle a to angle b, in [0, 2 pi)."""
    return (b - a) % (2 * math.pi)


def _arc_end(g, pick, at):
    """(end 1/2, new start angle, new end angle) for an arc whose end goes to the angle of point at so that
    the arc still holds the picked side; None when neither end can."""
    a0, a1 = g.FirstParameter, g.LastParameter
    up = math.atan2(pick.y - g.Center.y, pick.x - g.Center.x)
    uc = math.atan2(at.y - g.Center.y, at.x - g.Center.x)
    options = []
    if _ccw(a0, up) <= _ccw(a0, uc) + TOL and _ccw(a0, uc) > TOL:     # end 2 goes to the corner
        options.append((abs(_ccw(a1, uc) if _ccw(a1, uc) < math.pi else _ccw(a1, uc) - 2 * math.pi), 2,
                        a0, a0 + _ccw(a0, uc)))
    if _ccw(uc, up) <= _ccw(uc, a1) + TOL and _ccw(uc, a1) > TOL:     # end 1 goes to the corner
        options.append((abs(_ccw(uc, a0) if _ccw(uc, a0) < math.pi else _ccw(uc, a0) - 2 * math.pi), 1,
                        a1 - _ccw(uc, a1), a1))
    if not options:
        return None
    options.sort(key=lambda o: o[0])
    return options[0][1:]


def corner_arcs(sketch, first, first_pick, second, second_pick):
    """Corner for a line and an arc or two arcs: each is extended or trimmed to the point where their
    curves meet nearest the picks, keeping the side where it was picked; the two ends get a Coincident."""
    geos = sketch.Geometry
    g1, g2 = geos[first], geos[second]
    picks = [App.Vector(first_pick.x, first_pick.y, 0), App.Vector(second_pick.x, second_pick.y, 0)]
    try:
        hits = _full(g1).intersect(_full(g2))
    except Exception:
        hits = []
    hits = [App.Vector(h.X, h.Y, 0) for h in hits]
    if not hits:
        raise ValueError("The entities do not meet")
    at = min(hits, key=lambda h: (h - picks[0]).Length + (h - picks[1]).Length)
    plans = []
    for gid, g, pick in ((first, g1, picks[0]), (second, g2, picks[1])):
        if _type(g) == "LineSegment":
            d = g.EndPoint - g.StartPoint
            end = 2 if (pick - g.StartPoint).dot(d) < (at - g.StartPoint).dot(d) else 1
            plans.append((gid, end, None))
        else:
            arc = _arc_end(g, pick, at)
            if arc is None:
                raise ValueError("The arc cannot reach the corner on the picked side")
            plans.append((gid, arc[0], arc[1:]))

    def change():
        for gid, end, angles in plans:
            g = sketch.Geometry[gid]
            if angles is None:
                if (g.StartPoint if end == 1 else g.EndPoint).distanceToPoint(at) > TOL:
                    sketch.moveGeometry(gid, end, at)
                continue
            if (g.StartPoint if end == 1 else g.EndPoint).distanceToPoint(at) <= TOL:
                continue
            arc = Part.ArcOfCircle(Part.Circle(g.Center, App.Vector(0, 0, 1), g.Radius), angles[0], angles[1])
            geos = sketch.Geometry
            geos[gid] = arc
            sketch.Geometry = geos              # the same entity: its relations stay
        (a, ea, _x), (b, eb, _y) = plans
        already = any(c.Type == "Coincident" and {(c.First, c.FirstPos), (c.Second, c.SecondPos)}
                      == {(a, ea), (b, eb)} for c in sketch.Constraints)
        if not already:
            sketch.addConstraint(Sketcher.Constraint("Coincident", a, ea, b, eb))
        return []
    return _undo(sketch, "Trim", change)
