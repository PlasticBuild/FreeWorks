# SPDX-License-Identifier: LGPL-2.1-or-later
"""Shell thickness of a SOLIDWORKS part, written without SOLIDWORKS (shelledit-050).

A Shell's inner faces are its outer faces offset by the thickness. At a new thickness each inner plane moves along
its normal and each inner cylinder keeps its axis and takes the new offset radius; nothing else of the solid moves.
The edges on the moved faces then follow: circles take their cylinder's new radius, ellipses where two equal inner
cylinders meet at a mitre scale with them, lines are placed again on their two faces, intersection curves get new
charts (native_round_edit.settle), and every corner is solved onto all its faces. In the history, every stored copy
of the thickness in the Shell's record takes the new value, as the Fillet/Chamfer writer does for a radius.

Refused when an inner face has no single outer face at the thickness, is of another kind (cones, tori, splines), an
edge on a moved face is of a kind that cannot follow, or anything else of the solid rests on a moved face. The caller
checks the result against FreeCAD's rebuilt Body (native_shell_edit_save)."""
from dataclasses import dataclass
from math import isfinite
import re
from struct import unpack_from

from . import native_pad_stretch as ps
from . import native_round_edit as rounds
from . import native_round_intersections as cuts
from .native_pad_stretch import Refused, require  # noqa: F401  (Refused is part of this module's interface)

FEATURE = re.compile(r"Shell\d+$")
LINE, CIRCLE, ELLIPSE, PLANE, CYLINDER = 30, 31, 32, 50, 51
TOL = ps.TOL


@dataclass(frozen=True)
class Feature:
    name: str
    object_id: int
    d1: int
    value: float
    chamfer: bool
    copies: tuple


def find_feature(history, version, name):
    """The named Shell, its thickness (D1) and every stored copy of it in its record."""
    from .sldtree.archive import read_names, read_scalars
    require(FEATURE.match(name or ""), "Not a Shell")
    names = read_names(history)
    owners = [row for row in names if row.object_id is not None and isinstance(row.value, str)]
    rows = [row for row in owners if row.value == name]
    require(len(rows) == 1, "The feature %s is not in the history once" % name)
    row = rows[0]
    following = min([r.offset for r in owners if r.offset > row.offset] or [len(history)])
    scalars = [s for s in read_scalars(history, names, sw_version=version) if row.offset < s.offset < following]
    require(scalars, "%s has no stored thickness" % name)
    d1 = scalars[0]
    value = d1.value
    require(isfinite(value) and 1e-7 <= value <= 1., "Unexpected thickness of %s" % name)
    tol = 1e-12 * max(1., value)
    copies = []
    for at in range(row.offset, following - 7):
        v, = unpack_from("<d", history, at)
        for sign in (1, -1):
            if abs(v - sign * value) <= tol:
                copies.append((at, sign))
    require(any(at == d1.offset for at, _ in copies), "%s has an unexpected record" % name)
    return Feature(name, row.object_id, d1.offset, value, False, tuple(copies))


def _flat(v, a):
    return ps._sub(v, rounds._mul(a, ps._dot(v, a)))


def _partner(solid, face, surface, t, fids):
    """(outer surface, signed offset) of an inner face: the one outer face it is offset from by the thickness."""
    k = solid.k(surface)
    found = []
    for other in solid.faces():
        if id(other) in fids:
            continue
        s = solid.node(solid.get(other, "surface"))
        if s is None or solid.k(s) != k:
            continue
        if k == PLANE:
            n = rounds._unit(solid.get(surface, "normal"))
            if not rounds._parallel(solid.get(s, "normal"), n):
                continue
            h = ps._dot(ps._sub(solid.get(surface, "pvec"), solid.get(s, "pvec")), n)
            if abs(abs(h) - t) <= TOL:
                found.append((s, h))
        else:
            a = rounds._unit(solid.get(surface, "axis"))
            if not rounds._parallel(solid.get(s, "axis"), a):
                continue
            if ps._norm(_flat(ps._sub(solid.get(s, "pvec"), solid.get(surface, "pvec")), a)) > TOL:
                continue
            h = solid.get(surface, "radius") - solid.get(s, "radius")
            if abs(abs(h) - t) <= TOL:
                found.append((s, h))
    ids = {solid.i(s) for s, _ in found}
    require(len(ids) == 1, "A face of the shell is not offset from one outer face by the thickness")
    return found[0]


def plan(solid, oid, t, t2):
    """{surface index: {field: value}} for the Shell's inner faces at thickness t2."""
    faces = rounds._feature_faces(solid, oid)
    require(faces, "The Shell has no faces in the solid")
    fids = {id(f) for f in faces}
    changes = {}
    for face in faces:
        surface = solid.node(solid.get(face, "surface"))
        k = solid.k(surface)
        require(k in (PLANE, CYLINDER), "A face of the shell is of a kind this writer cannot offset (Parasolid type %d)"
                % k)
        outer, h = _partner(solid, face, surface, t, fids)
        h2 = h * t2 / t
        if k == PLANE:
            n = rounds._unit(solid.get(surface, "normal"))
            p = solid.get(surface, "pvec")
            changes.setdefault(solid.i(surface), {})["pvec"] = rounds._add(p, rounds._mul(n, h2 - h))
        else:
            r2 = solid.get(outer, "radius") + h2
            require(r2 > 1e-7, "The new thickness leaves no room inside a round face")
            changes.setdefault(solid.i(surface), {})["radius"] = r2
    return faces, changes


def follow(before, after, faces, changes):
    """Place every edge and corner of the moved faces again on the moved surfaces (not intersection curves: those
    are recomputed by native_round_edit.settle). Adds what it sets to changes."""
    moved = {i for i in changes}
    surfaces = {}
    for geometry, vertex in after.incidences():
        if after.k(after.nodes[geometry]) in cuts.KINDS + (cuts.TORUS, cuts.SPHERE):
            surfaces.setdefault(vertex, []).append(after.nodes[geometry])
    done, corners = set(), {}
    for face in faces:
        face = after.nodes[before.i(face)]
        for fin, edge, curve, other, osurf in rounds._neighbours(after, face):
            require(curve is not None and osurf is not None, "An open edge on the shell")
            if after.i(curve) in done:
                continue
            done.add(after.i(curve))
            k = after.k(curve)
            mine = after.node(after.get(face, "surface"))
            if k == ps.INTERSECTION:
                require(after.k(osurf) in cuts.KINDS, "An intersection edge of the shell meets a face this writer "
                        "cannot place")
                if after.k(mine) == CYLINDER and after.k(osurf) == CYLINDER:
                    # a round wall the same size as a round face crossing it: the crossing would change its edges
                    old_gap = before.get(before.nodes[after.i(mine)], "radius") - after.get(osurf, "radius")
                    gap = after.get(mine, "radius") - after.get(osurf, "radius")
                    require(abs(gap) > 1e-5 and gap * old_gap > 0, "The new thickness makes a round face of the "
                            "shell as big as a round face that crosses it")
            elif k == LINE:
                d = rounds._unit(after.get(curve, "direction"))
                old = after.get(curve, "pvec")
                p = cuts.solve(after, [mine, osurf, (old, d)], old)
                after.graph.set_value(curve, "pvec", p)
                changes.setdefault(after.i(curve), {})["pvec"] = p
            elif k == CIRCLE:
                _circle(after, curve, mine, osurf)
                changes.setdefault(after.i(curve), {}).update(
                    centre=after.get(curve, "centre"), radius=after.get(curve, "radius"))
            elif k == ELLIPSE:
                _ellipse(before, after, curve, mine, osurf, moved, changes)
            else:
                raise Refused("An edge of the shell is of a kind this writer cannot place (Parasolid type %d)" % k)
            for vertex in after.edge_vertices(edge):
                index = after.i(vertex)
                if index in corners:
                    continue
                around = surfaces.get(index, [])
                point = after.node(after.get(vertex, "point"))
                old = before.get(before.nodes[after.i(point)], "pvec")
                require(len(around) >= 3 or k in (CIRCLE, ELLIPSE), "A corner of the shell has fewer than three faces")
                if k == ELLIPSE:        # on a mitre ellipse: it scaled about its centre (its faces may only touch)
                    c = after.get(curve, "centre")
                    f = after.get(curve, "major_radius") / before.get(before.nodes[after.i(curve)], "major_radius")
                    p = rounds._add(c, rounds._mul(ps._sub(old, c), f))
                    require(all(abs(cuts.value(after, s, p)) <= 1e-10 for s in around),
                            "A corner of the shell could not be placed on all its faces")
                elif len(around) >= 3:
                    p = cuts.solve(after, rounds._best_three(after, around, old) + around, old)
                else:                   # a seam corner on a whole circle: on the circle, at the same angle
                    p = _on_circle(after, curve, old)
                after.graph.set_value(point, "pvec", p)
                changes.setdefault(after.i(point), {})["pvec"] = p
                corners[index] = p


def _circle(after, curve, a, b):
    """A circle where a cylinder meets a plane square to its axis."""
    cyl, plane = (a, b) if after.k(a) == CYLINDER else (b, a)
    require(after.k(cyl) == CYLINDER and after.k(plane) == PLANE, "A round edge of the shell is not where a round "
            "face meets a flat one")
    axis = rounds._unit(after.get(cyl, "axis"))
    n = rounds._unit(after.get(plane, "normal"))
    require(rounds._parallel(axis, n) and rounds._parallel(after.get(curve, "normal"), axis),
            "A round edge of the shell is not square to its face")
    o = after.get(cyl, "pvec")
    s = ps._dot(ps._sub(after.get(plane, "pvec"), o), n) / ps._dot(axis, n)
    centre = rounds._add(o, rounds._mul(axis, s))
    after.graph.set_value(curve, "centre", centre)
    after.graph.set_value(curve, "radius", after.get(cyl, "radius"))


def _ellipse(before, after, curve, a, b, moved, changes):
    """A mitre ellipse between two cylinders of the same radius whose axes meet: it scales with the radius."""
    require(after.k(a) == CYLINDER and after.k(b) == CYLINDER and after.i(a) in moved and after.i(b) in moved,
            "An elliptic edge of the shell is not a mitre between two inner round faces")
    old_a, old_b = before.nodes[after.i(a)], before.nodes[after.i(b)]
    r, r2 = before.get(old_a, "radius"), after.get(a, "radius")
    require(abs(before.get(old_b, "radius") - r) <= TOL and abs(after.get(b, "radius") - r2) <= TOL,
            "An elliptic edge of the shell is between round faces of different sizes")
    c = after.get(curve, "centre")
    for s in (a, b):
        axis = rounds._unit(after.get(s, "axis"))
        require(ps._norm(_flat(ps._sub(c, after.get(s, "pvec")), axis)) <= TOL,
                "An elliptic edge of the shell is not centred on the round faces' axes")
    f = r2 / r
    for field in ("major_radius", "minor_radius"):
        value = after.get(curve, field) * f
        after.graph.set_value(curve, field, value)
        changes.setdefault(after.i(curve), {})[field] = value


def _on_circle(after, curve, p):
    """A seam corner on a whole circle: the point of the new circle in the old point's direction."""
    centre, radius = after.get(curve, "centre"), after.get(curve, "radius")
    v = _flat(ps._sub(p, centre), rounds._unit(after.get(curve, "normal")))
    return rounds._add(centre, rounds._mul(rounds._unit(v), radius))


def resized(raw, feature, new, codec, xt):
    """(raw Parasolid, Solid, changes) of the active solid with the Shell at the new thickness."""
    graph = codec["decode"](xt, raw)
    require(graph.encode(xt) == raw, "The saved solid does not round-trip exactly")
    before = rounds.Local(graph)
    pairs = ps.checked_pairs(before)
    faces, changes = plan(before, feature.object_id, feature.value, new)
    rounds.stays(before, changes)
    copy = codec["decode"](xt, raw)
    after = rounds.Local(copy)
    rounds.apply(after, changes)
    follow(before, after, faces, changes)
    rounds.settle(before, after, changes)
    require(ps.consistent(after, pairs) <= TOL, "A point leaves a face or edge it was on")
    rounds.edges_hold(before, after, changes)
    data = copy.encode(xt)
    back = codec["decode"](xt, data)
    require(back.nodes == copy.nodes, "The resized solid failed typed readback")
    return data, after, changes


def rewrite(data, name, new, *, accept=None, codecs=None):
    """The source part with Shell `name` at `new` metres thick. Returns (bytes, details)."""
    from .sw2fc import xt
    from .part_save_version import format_from_streams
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
    require(isfinite(new) and 1e-7 <= new <= 1. and abs(new - feature.value) > 1e-12, "Unsupported new thickness")
    active, tail = ps.split_partition(streams[rounds.PARTITION])
    if tail:
        _, rest = ps.split_partition(tail)
        require(not rest, "Unexpected extra solid frames")
    raw, solid, changes = resized(active, feature, new, graph_codec, xt)
    if accept is not None:
        require(accept(solid), "The new shell does not match the shape FreeCAD rebuilt")
    old_box = ps.model_box(streams)
    before = rounds.Local(graph_codec["decode"](xt, active))
    box = rounds.bounds(old_box, before, solid, changes)
    replacements = ps.write_bounds(streams, old_box, box) if box != tuple(old_box) else {}
    replacements[rounds.PARTITION] = ps.frame(raw)
    if rounds.KEYWORDS in streams:
        replacements[rounds.KEYWORDS] = rounds.write_keywords(streams[rounds.KEYWORDS], feature, new)
    replacements[rounds.HISTORY] = rounds.write_history(streams[rounds.HISTORY], feature, new)
    result = archive_codec["rewrite_archive"](archive, replacements, relocate=True)
    if rounds.DISPLAY in archive.streams:
        from .native_archive_cache import omit_display
        result = omit_display(archive_codec, archive_codec["parse_archive"](result))
    from .native_history_levels import _tree
    reads_back(_tree(data), _tree(result), name, new)
    details = {"feature": name, "old": feature.value, "new": new, "changed": len(changes),
               "copies": len(feature.copies), "version": version}
    return result, details


def reads_back(old, new, name, value):
    """Refused unless the tree reader reads the written part as the source with the Shell at `value` metres. A source
    it cannot read must stay unreadable (FreeCAD's shape check is then all there is)."""
    if not old or not old.get("features"):
        require(not (new and new.get("features")), "The written history reads differently from the part as opened")
        return
    require(new and (new.get("errors") or []) == (old.get("errors") or []), "The written history does not read back")
    a, b = old["features"], new["features"]
    require([f.get("name") for f in a] == [f.get("name") for f in b], "The written history lists other features")
    for f, g in zip(a, b):
        if f.get("name") == name:
            got = g.get("thickness")
            require(got is not None and abs(got - value * 1000.) <= 1e-6, "The written thickness does not read back")
            continue
        require(all(f.get(key) == g.get(key) for key in rounds.SIZES + ("thickness",)),
                "%s's size changed in the history" % f.get("name"))
        require((f.get("sketch") or {}).get("segments") == (g.get("sketch") or {}).get("segments") and
                (f.get("sketch") or {}).get("to_model") == (g.get("sketch") or {}).get("to_model"),
                "%s's sketch changed in the history" % f.get("name"))
