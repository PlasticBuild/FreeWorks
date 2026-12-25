# SPDX-License-Identifier: LGPL-2.1-or-later
"""Lines and arcs from Convert Entities stay on their model edge when they are cut shorter.

A converted line or arc is held at its two ends, each on an end of the edge. A tool that takes one of these ends away
(Trim, Sketch Fillet) left the rest held at one end only: it looked right, and turned away from the edge when the part
was changed. What is left gets its cut end On the edge, and an arc the edge's centre."""

import FreeCAD as App
import Part

from . import dimtools

TOL = 1e-6


def _fw_log(site, err):
    try:
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        pass


def _on(geo, edge):
    """Curve geo runs along the line or circle of edge."""
    kind = dimtools._kind(geo)
    if kind not in ("line", "arc") or kind != dimtools._kind(edge):
        return False
    if kind == "arc":
        return (geo.Center - edge.Center).Length < TOL and abs(geo.Radius - edge.Radius) < TOL
    way = edge.EndPoint - edge.StartPoint
    if way.Length < TOL:
        return False
    way.normalize()
    return all((p - edge.StartPoint).cross(way).Length < TOL for p in (geo.StartPoint, geo.EndPoint))


def _ties(constraints):
    """{curve: [(index, the curve's point, model edge, relation)]}: what holds a curve to the model. An arc's ends are held
    on the ends of the edges beside its own."""
    out = {}
    for i, c in enumerate(constraints):
        for g, pos, e in ((c.First, c.FirstPos, c.Second), (c.Second, c.SecondPos, c.First)):
            if g >= 0 and -2000 < e <= -3 and c.Type in ("Coincident", "PointOnObject", "Tangent"):
                out.setdefault(g, []).append((i, int(pos), e, c))
    return out


def _own(geo, edges, held):
    """The model edge that curve geo is on, first among those it is held to; None when it is on none. An arc that was cut
    can be held only at the end of the edge beside its own."""
    near = sorted({e for _i, _pos, e, _c in held}, reverse=True)
    own = next((e for e in near if _on(geo, edges[-e - 1])), None)
    return own if own is not None else next((e for e in range(-3, -len(edges) - 1, -1) if e not in near and
                                             _on(geo, edges[-e - 1]) and _within(geo, edges[-e - 1])), None)


def _within(geo, edge):
    """A piece of edge itself. A line drawn from its end further along the same line is not."""
    shape = edge.toShape()
    return all(shape.distToShape(Part.Vertex(p))[0] < 1e-5 for p in (geo.StartPoint, geo.EndPoint))


def _relations(constraints, numbers):
    """{lasting id: its relations}, each told by its kind and by what it is with. A dimension's value doesn't count."""
    def name(g):
        return numbers[g] if 0 <= g < len(numbers) else (g,)
    out = {}
    for c in constraints:
        ends = frozenset(((name(c.First), int(c.FirstPos)), (name(c.Second), int(c.SecondPos))))
        for g in {c.First, c.Second}:
            if 0 <= g < len(numbers):
                out.setdefault(numbers[g], set()).add((c.Type, ends))
    return out


def _pieces(constraints, geometry, edges, numbers, relations, out):
    """Adds the pieces that are on their edge only through the piece beside them (Split Entities)."""
    found = bool(out)
    while found:
        found = False
        for c in constraints:
            for a, b in ((c.First, c.Second), (c.Second, c.First)):
                if min(a, b) < 0 or max(a, b) >= len(numbers) or numbers[a] not in out or numbers[b] in out:
                    continue
                e = out[numbers[a]][0]
                if _on(geometry[b], edges[-e - 1]):
                    out[numbers[b]] = (e, relations.get(numbers[b], set()))
                    found = True


def read(sketch):
    """{lasting id: (model edge, its relations)} of the curves on a model edge."""
    out = {}
    try:
        constraints = sketch.Constraints
        ties = _ties(constraints)
        if not ties:
            return out
        geometry, edges = sketch.Geometry, sketch.ExternalGeo
        numbers = [sketch.getGeometryId(g) for g in range(len(geometry))]
        relations = None
        for g, held in ties.items():
            e = _own(geometry[g], edges, held)
            if e is not None:
                relations = relations or _relations(constraints, numbers)
                out[numbers[g]] = (e, relations.get(numbers[g], set()))
        _pieces(constraints, geometry, edges, numbers, relations, out)
        if out:
            out[None] = set(numbers)
    except Exception as err:
        _fw_log("onedge.py:read", err)
    return out


def give_back(sketch, held):
    """held: read() before the tool. The curves that lost a relation with it, and their new pieces, are held to their edge
    wherever they can leave it now."""
    if not held:
        return
    try:
        geometry, edges, loose = sketch.Geometry, sketch.ExternalGeo, []
        numbers = [sketch.getGeometryId(g) for g in range(len(geometry))]
        there, left = {number: g for g, number in enumerate(numbers)}, _relations(sketch.Constraints, numbers)
        cut = {e for number, (e, before) in ((n, v) for n, v in held.items() if n is not None)
               if number not in there or before - left.get(number, set())}
        if not cut:
            return
        for number, g in there.items():
            if sketch.getConstruction(g) and number not in held:
                continue                    # a kept corner's own lines, or what Trim keeps as construction
            if number in held:
                e = held[number][0]
                if e in cut and _on(geometry[g], edges[-e - 1]):
                    loose.append((g, e))
            elif number not in held[None]:
                e = next((e for e in cut if _on(geometry[g], edges[-e - 1])), None)
                if e is not None:
                    loose.append((g, e))
        for g, e in loose:
            _hold(sketch, g, e, dimtools._kind(geometry[g]))
    except Exception as err:
        _fw_log("onedge.py:give back", err)


def _hold(sketch, g, e, kind):
    C = dimtools._constraint
    mine = _ties(sketch.Constraints).get(g, ())
    ends = {pos for _i, pos, x, c in mine if c.Type == "Coincident" or c.Type == "PointOnObject" and x == e}
    if kind == "arc" and 3 not in ends and not {1, 2} <= ends:
        # held at both ends, it was given its centre by a Tangent at one of them: now it has the edge's own
        at_end = [i for i, _pos, x, c in mine if c.Type == "Tangent" and x == e]
        tangents = [sketch.Constraints[i] for i in at_end]
        for i in reversed(at_end):
            sketch.delConstraint(i)
        if dimtools.attempt(sketch, C("Coincident", g, 3, e, 3)) is None and tangents:
            sketch.addConstraint(tangents)
    for pos in (1, 2):
        if pos not in ends:
            dimtools.attempt(sketch, C("PointOnObject", g, pos, e))         # refused when the rest says it already


def own_edge(sketch, constraints=None):
    """Indexes of the Coincident relations that hold the ends of converted curves on the model."""
    constraints = sketch.Constraints if constraints is None else constraints
    out = set()
    ties = _ties(constraints)
    if ties:
        geometry, edges = sketch.Geometry, sketch.ExternalGeo
        for g, held in ties.items():
            found = [i for i, pos, _e, c in held if c.Type == "Coincident" and pos in (1, 2)]
            if found and _own(geometry[g], edges, held) is not None:
                out.update(found)
    return out


def join(sketch, a, pa, b, pb, keep=True):
    """The corner of two converted curves: each end was held on its own edge's end, and nothing said that the two ends
    meet. FreeCAD rounds only a corner that is joined, and with both ties on one corner the sketch was over-defined.
    The two ends are joined, and the corner keeps the first of the ties (none without keep: give_back() holds the ends).
    Returns what undo_join() needs, or None when it was no such corner."""
    constraints, corner = sketch.Constraints, {(a, pa), (b, pb)}

    def ends(c):
        return {(c.First, int(c.FirstPos)), (c.Second, int(c.SecondPos))}
    beside = [i for i, c in enumerate(constraints) if c.Type == "Coincident" and ends(c) & corner
              and any(g <= -3 for g, _pos in ends(c))]
    if any(c.Type in ("Coincident", "Tangent", "Perpendicular") and ends(c) == corner for c in constraints):
        return None                 # drawn, or joined before
    if len({end for i in beside for end in ends(constraints[i]) & corner}) < 2:
        return None
    gone = beside[1:] if keep else beside
    for i in reversed(gone):
        sketch.delConstraint(i)
    sketch.addConstraint(dimtools._constraint("Coincident", a, pa, b, pb))
    return corner, [constraints[i] for i in gone]


def undo_join(sketch, joined):
    """The corner as it was, when the tool could not cut it."""
    if joined is None:
        return
    corner, gone = joined
    for i, c in reversed(list(enumerate(sketch.Constraints))):
        if c.Type == "Coincident" and {(c.First, int(c.FirstPos)), (c.Second, int(c.SecondPos))} == corner:
            sketch.delConstraint(i)
            break
    sketch.addConstraint(gone)
    sketch.solve()
