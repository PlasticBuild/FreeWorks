# SPDX-License-Identifier: LGPL-2.1-or-later
"""Angle of a SOLIDWORKS Draft, written without SOLIDWORKS (draftangle-050).

A Draft tilts each of its faces (planes here) away from the pull direction, the normal of its neutral plane, about
the line where the face meets the neutral plane (its hinge). At a new angle each drafted plane turns about its hinge
to the new angle; nothing else of the solid moves. The edges on the turned planes follow: a line between two planes
takes their new common direction and is placed again on both, and every corner is solved onto all its faces. In the
history, the angle and every stored copy of it in the Draft's record take the new value (SOLIDWORKS's own edit,
featcap-01 job 31, 5 -> 3 degrees, changed exactly those and dimension display positions, which are left as they are).

The record says neither which plane is neutral nor which faces are drafted (they keep the owner of the feature that
made them). Every plane face of the solid is a candidate neutral plane, with the plane faces at the stored angle to it
as the drafted faces (for a drafted block: its bottom and its top, each with the four sides); the caller's shape check against FreeCAD's rebuilt Body
chooses, and without one only a single candidate is written. Refused when a drafted face is not a plane, an edge on a
drafted face is not a line between planes, or a corner cannot be placed. The caller is native_draft_angle_save."""
from dataclasses import dataclass
from math import cos, isfinite, pi, sin
import re
from struct import unpack_from

from . import native_pad_stretch as ps
from . import native_round_edit as rounds
from . import native_round_intersections as cuts
from .native_pad_stretch import Refused, require  # noqa: F401  (Refused is part of this module's interface)

FEATURE = re.compile(r"Draft\d+$")
LINE, PLANE = 30, 50
TOL = ps.TOL
DEGREE = pi / 180.


@dataclass(frozen=True)
class Feature:
    name: str
    object_id: int
    d1: int
    value: float            # radians
    chamfer: bool
    copies: tuple


def find_feature(history, version, name):
    """The named Draft, its angle (D1, radians) and every stored copy of it in its record."""
    from .sldtree.archive import read_names, read_scalars
    require(FEATURE.match(name or ""), "Not a Draft")
    names = read_names(history)
    owners = [row for row in names if row.object_id is not None and isinstance(row.value, str)]
    rows = [row for row in owners if row.value == name]
    require(len(rows) == 1, "The feature %s is not in the history once" % name)
    row = rows[0]
    following = min([r.offset for r in owners if r.offset > row.offset] or [len(history)])
    scalars = [s for s in read_scalars(history, names, sw_version=version) if row.offset < s.offset < following]
    require(scalars, "%s has no stored angle" % name)
    d1 = scalars[0]
    value = d1.value
    require(isfinite(value) and 1e-6 <= value <= 89. * DEGREE, "Unexpected angle of %s" % name)
    tol = 1e-12 * max(1., value)
    copies = []
    for at in range(row.offset, following - 7):
        v, = unpack_from("<d", history, at)
        if abs(v - value) <= tol:
            copies.append((at, 1))
    require(any(at == d1.offset for at, _ in copies), "%s has an unexpected record" % name)
    return Feature(name, row.object_id, d1.offset, value, False, tuple(copies))


def _cross(a, b):
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def neutrals(solid, angle):
    """[((point, unit normal), drafted faces)]: every distinct plane of the solid as neutral plane, with the plane
    faces at `angle` to it (SOLIDWORKS keeps a drafted face's owner, so the faces are found by their angle)."""
    planes = [(f, solid.node(solid.get(f, "surface"))) for f in solid.faces()]
    planes = [(f, s) for f, s in planes if solid.k(s) == PLANE]
    found = []
    for _, n in planes:
        p = rounds._unit(solid.get(n, "normal"))
        q = solid.get(n, "pvec")
        if any(abs(abs(ps._dot(p, u)) - 1.) <= 1e-12 and abs(ps._dot(ps._sub(q, c), u)) <= TOL for (c, u), _ in found):
            continue
        faces = [f for f, s in planes if abs(abs(ps._dot(rounds._unit(solid.get(s, "normal")), p)) - sin(angle))
                 <= 1e-9]
        if faces:
            found.append(((q, p), faces))
    return found


def plan(solid, faces, neutral, old, new):
    """{surface index: {normal, pvec}} for the drafted planes turned about their hinges to `new` radians."""
    c, p = neutral
    changes = {}
    for face in faces:
        s = solid.node(solid.get(face, "surface"))
        require(solid.k(s) == PLANE, "A drafted face is of a kind this writer cannot turn (Parasolid type %d)"
                % solid.k(s))
        n = rounds._unit(solid.get(s, "normal"))
        sign = 1. if ps._dot(n, p) > 0 else -1.
        hinge = rounds._unit(_cross(n, p))
        m = rounds._unit(ps._sub(n, rounds._mul(p, ps._dot(n, p))))     # the face's normal square to the pull
        require(abs(ps._dot(n, p) - sign * sin(old)) <= 1e-9, "A drafted face is not at the stored angle")
        n2 = rounds._add(rounds._mul(m, cos(new)), rounds._mul(p, sign * sin(new)))
        # the point of the hinge nearest the plane's own point: on the face's plane and on the neutral plane
        q = solid.get(s, "pvec")
        on = cuts.solve(solid, [s, (c, p), (q, hinge)], q) if abs(ps._dot(ps._sub(q, c), p)) > TOL else q
        changes[solid.i(s)] = {"normal": n2, "pvec": on}
    return changes


def follow(before, after, faces, changes, pull):
    """Place every edge and corner of the turned planes again on the turned surfaces. Adds what it sets to changes.
    A line's point keeps its height along the pull (or, on a line square to the pull, its place along the line), so a
    turn and its undo give the same points."""
    surfaces = {}
    for geometry, vertex in after.incidences():
        if after.k(after.nodes[geometry]) in cuts.KINDS + (cuts.TORUS, cuts.SPHERE):
            surfaces.setdefault(vertex, []).append(after.nodes[geometry])
    done, corners = set(), set()
    for face in faces:
        face = after.nodes[before.i(face)]
        mine = after.node(after.get(face, "surface"))
        for fin, edge, curve, other, osurf in rounds._neighbours(after, face):
            require(curve is not None and osurf is not None, "An open edge on a drafted face")
            if after.i(curve) not in done:
                done.add(after.i(curve))
                require(after.k(curve) == LINE and after.k(osurf) == PLANE,
                        "An edge of a drafted face is not a line between planes")
                old = before.get(before.nodes[after.i(curve)], "pvec")
                d0 = after.get(curve, "direction")
                d = rounds._unit(_cross(after.get(mine, "normal"), after.get(osurf, "normal")))
                d = d if ps._dot(d, d0) > 0 else rounds._mul(d, -1.)
                p = cuts.solve(after, [mine, osurf, (old, pull if abs(ps._dot(d, pull)) > .1 else d)], old)
                after.graph.set_value(curve, "direction", d)
                after.graph.set_value(curve, "pvec", p)
                changes.setdefault(after.i(curve), {}).update(direction=d, pvec=p)
            for vertex in after.edge_vertices(edge):
                index = after.i(vertex)
                if index in corners:
                    continue
                corners.add(index)
                around = surfaces.get(index, [])
                require(len(around) >= 3, "A corner of a drafted face has fewer than three faces")
                point = after.node(after.get(vertex, "point"))
                old = before.get(before.nodes[after.i(point)], "pvec")
                p = cuts.solve(after, rounds._best_three(after, around, old) + around, old)
                after.graph.set_value(point, "pvec", p)
                changes.setdefault(after.i(point), {})["pvec"] = p


def _no_flip(before, after):
    """Every line edge keeps its length's sense: a face the turn would shrink through itself is refused."""
    for edge in after.edges():
        curve = after.node(after.get(edge, "curve"))
        ends = after.edge_vertices(edge)
        if after.k(curve) != LINE or len(ends) != 2:
            continue
        a, b = (after.get(after.node(after.get(v, "point")), "pvec") for v in ends)
        a0, b0 = (before.get(before.node(before.get(before.nodes[after.i(v)], "point")), "pvec") for v in ends)
        d = after.get(curve, "direction")
        old = ps._dot(ps._sub(b0, a0), before.get(before.nodes[after.i(curve)], "direction"))
        new = ps._dot(ps._sub(b, a), d)
        require(new * old > 0 and abs(new) > 1e-6, "At the new angle a drafted face would close up")


def turned(raw, feature, new, codec, xt, neutral, indices):
    graph = codec["decode"](xt, raw)
    require(graph.encode(xt) == raw, "The saved solid does not round-trip exactly")
    before = rounds.Local(graph)
    pairs = ps.checked_pairs(before)
    faces = [before.nodes[i] for i in indices]
    changes = plan(before, faces, neutral, feature.value, new)
    rounds.stays(before, changes)
    copy = codec["decode"](xt, raw)
    after = rounds.Local(copy)
    rounds.apply(after, changes)
    follow(before, after, faces, changes, neutral[1])
    require(ps.consistent(after, pairs) <= TOL, "A point leaves a face or edge it was on")
    rounds.edges_hold(before, after, changes)
    _no_flip(before, after)
    data = copy.encode(xt)
    back = codec["decode"](xt, data)
    require(back.nodes == copy.nodes, "The turned solid failed typed readback")
    return data, after, changes


def candidates(active, feature, new, codec, xt):
    """[(neutral plane, raw, solid, changes)] for every neutral plane the solid allows that can be written."""
    before = rounds.Local(codec["decode"](xt, active))
    found = neutrals(before, feature.value)
    require(found, "No plane face of the part is at the Draft's angle")
    out, last = [], None
    for neutral, faces in found:
        try:
            out.append((neutral,) + turned(active, feature, new, codec, xt, neutral, [before.i(f) for f in faces]))
        except Refused as exc:
            last = exc
    if not out:
        raise last
    return out


def rewrite(data, name, new, *, accept=None, codecs=None):
    """The source part with Draft `name` at `new` radians. Returns (bytes, details)."""
    from .sw2fc import xt
    from .part_save_version import format_from_streams
    from .native_history_levels import _tree
    if codecs is None:
        from .native_body_position import codecs as load
        codecs = load()
    archive_codec, graph_codec = codecs
    archive = archive_codec["parse_archive"](data)
    streams = {key: member.expanded for key, member in archive.streams.items()}
    require(sum(key.endswith("-ResolvedFeatures") for key in streams) == 1 and rounds.PARTITION in streams,
            "Expected one configuration")
    version = format_from_streams(streams)
    feature = find_feature(streams[rounds.HISTORY], version, name)
    require(isfinite(new) and 1e-6 <= new <= 89. * DEGREE and abs(new - feature.value) > 1e-12, "Unsupported new angle")
    active, tail = ps.split_partition(streams[rounds.PARTITION])
    if tail:
        _, rest = ps.split_partition(tail)
        require(not rest, "Unexpected extra solid frames")
    found = candidates(active, feature, new, graph_codec, xt)
    if accept is None:
        require(len(found) == 1, "The Draft's neutral plane is not known without FreeCAD's rebuilt shape")
        chosen = found
    else:
        chosen = [c for c in found if accept(c[2])]
        require(len(chosen) == 1, "The new draft does not match the shape FreeCAD rebuilt")
    neutral, raw, solid, changes = chosen[0]
    old_box = ps.model_box(streams)
    before = rounds.Local(graph_codec["decode"](xt, active))
    box = _bounds(old_box, before, solid, changes)
    replacements = ps.write_bounds(streams, old_box, box) if box != tuple(old_box) else {}
    replacements[rounds.PARTITION] = ps.frame(raw)
    if rounds.KEYWORDS in streams:
        replacements[rounds.KEYWORDS] = rounds.write_keywords(streams[rounds.KEYWORDS], feature, new, unit=DEGREE)
    replacements[rounds.HISTORY] = rounds.write_history(streams[rounds.HISTORY], feature, new)
    result = archive_codec["rewrite_archive"](archive, replacements, relocate=True)
    if rounds.DISPLAY in archive.streams:
        from .native_archive_cache import omit_display
        result = omit_display(archive_codec, archive_codec["parse_archive"](result))
    reads_back(_tree(data), _tree(result), name, new)
    details = {"feature": name, "old": feature.value, "new": new, "changed": len(changes),
               "copies": len(feature.copies), "version": version, "neutral": neutral, "candidates": len(found)}
    return result, details


def _bounds(old_box, before, after, changes):
    """The model box after the edit. A draft that shrinks a side is known exactly only when every edge of the part is
    a line: the box is then its corners' extent (SOLIDWORKS's own box for featcap-01 job 31 is exactly that)."""
    try:
        return rounds.bounds(old_box, before, after, changes)
    except Refused:
        if not all(after.k(after.node(after.get(e, "curve"))) == LINE for e in after.edges()):
            raise
    points = [after.get(n, "pvec") for n in after.nodes.values() if after.k(n) == 29]
    old = [before.get(n, "pvec") for n in before.nodes.values() if before.k(n) == 29]
    high0, low0 = [max(p[i] for p in old) for i in range(3)], [min(p[i] for p in old) for i in range(3)]
    require(all(abs(a - b) <= 1e-12 for a, b in zip(high0 + low0, list(old_box[3:9]))),
            "The part's outer size is not its corners' extent")
    return ps._box([max(p[i] for p in points) for i in range(3)], [min(p[i] for p in points) for i in range(3)])


def _angle(row):
    for d in row.get("dimensions") or []:
        if d.get("name", "").startswith("D1@"):
            return d.get("system_value")
    return None


def reads_back(old, new, name, value):
    """Refused unless the tree reader reads the written part as the source with the Draft at `value` radians."""
    require(old and old.get("features"), "The part's history cannot be read")
    require(new and (new.get("errors") or []) == (old.get("errors") or []), "The written history does not read back")
    a, b = old["features"], new["features"]
    require([f.get("name") for f in a] == [f.get("name") for f in b], "The written history lists other features")
    for f, g in zip(a, b):
        if f.get("name") == name:
            got = _angle(g)
            require(got is not None and abs(got - value) <= 1e-9, "The written angle does not read back")
            continue
        require(all(f.get(key) == g.get(key) for key in rounds.SIZES + ("thickness",)) and _angle(f) == _angle(g),
                "%s's size changed in the history" % f.get("name"))
        require((f.get("sketch") or {}).get("segments") == (g.get("sketch") or {}).get("segments") and
                (f.get("sketch") or {}).get("to_model") == (g.get("sketch") or {}).get("to_model"),
                "%s's sketch changed in the history" % f.get("name"))
