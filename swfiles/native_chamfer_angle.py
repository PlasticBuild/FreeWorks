# SPDX-License-Identifier: LGPL-2.1-or-later
"""Angle of a SOLIDWORKS Distance-Angle chamfer round a circular edge, written without SOLIDWORKS (chamferangle-050).

Every chamfer of the 51-part corpus is a cone between a flat face and a round face on the same axis (a bore's or a
boss's edge). SOLIDWORKS's own angle edit (featcap-03 job 37, 1 mm x 45 -> 30 deg) shows the distance runs along the
face the chamfer was measured from and the other leg is distance x tan(angle): the circle on that face stays, the
circle on the other face moves, and the cone between them takes the new point angle. At 45 deg both legs are equal,
so a 45-deg original does not say which face carries the distance: both are written and the caller's shape check
against FreeCAD's rebuilt Body picks the one that matches (in plain Python the caller names the face).

In the history, every copy of the angle (D2) in the chamfer's record takes the new value, as SOLIDWORKS's edit did;
it also moved the angle dimension's display geometry, which is left as it is. KeyWords D2 takes the new value.
Distance edits are native_round_edit's; a change of both at once is refused."""
from dataclasses import dataclass
from math import isfinite, pi, sqrt, tan
import re
from struct import pack_into, unpack_from

from . import native_pad_stretch as ps
from . import native_round_edit as rounds
from .native_pad_stretch import Refused, require  # noqa: F401  (Refused is part of this module's interface)

FEATURE = re.compile(r"Chamfer\d+$")
POINT, CIRCLE, PLANE, CYLINDER, CONE = 29, 31, 50, 51, 52
DEGREE = pi / 180.


@dataclass(frozen=True)
class Feature:
    name: str
    object_id: int
    distance: float
    angle: float
    copies: tuple           # offsets of the angle's copies


def find_feature(history, version, name, tree):
    from .sldtree.archive import read_names
    require(FEATURE.match(name or ""), "Not a Chamfer")
    rows = [f for f in (tree or {}).get("features", []) if f.get("name") == name]
    require(len(rows) == 1 and rows[0].get("angle") is not None and rows[0].get("distance") is not None,
            "%s is not a Distance-Angle chamfer the history reader reads" % name)
    angle, distance = rows[0]["angle"], rows[0]["distance"] / 1000.
    names = read_names(history)
    owners = [r for r in names if r.object_id is not None and isinstance(r.value, str)]
    mine = [r for r in owners if r.value == name]
    require(len(mine) == 1, "The feature %s is not in the history once" % name)
    start = mine[0].offset
    end = min([r.offset for r in owners if r.offset > start] or [len(history)])
    copies = tuple(at for at in range(start, end - 7) if unpack_from("<d", history, at)[0] == angle)
    require(copies, "%s has no stored angle" % name)
    return Feature(name, mine[0].object_id, distance, angle, copies)


def write_history(history, feature, new):
    out = bytearray(history)
    for at in feature.copies:
        pack_into("<d", out, at, new)
    return bytes(out)


def write_keywords(keywords, feature, new):
    head = (' id="%d" Name="%s"' % (feature.object_id, feature.name)).encode()
    found = list(re.finditer(rb"<[A-Za-z]+" + re.escape(head) + rb'[^>]*>.*?<Dimension Name="D2">(-?[0-9.]+)',
                             keywords, re.S))
    if len(found) != 1:
        return keywords
    from decimal import Decimal, ROUND_HALF_UP
    v = Decimal(repr(new / DEGREE)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP).normalize()
    a, b = found[0].span(1)
    return keywords[:a] + format(v, "f").encode() + keywords[b:]


def parts(solid, face):
    """(cone, plane circle, round circle, cylinder radius, plane level, axis) of one chamfered edge."""
    cone = solid.node(solid.get(face, "surface"))
    require(solid.k(cone) == CONE, "The chamfer's face is not a cone")
    axis = rounds._unit(solid.get(cone, "axis"))
    on_plane = on_round = None
    for fin, edge, curve, other, osurf in rounds._neighbours(solid, face):
        require(curve is not None and solid.k(curve) == CIRCLE and osurf is not None, "A chamfer edge is not a circle")
        if solid.k(osurf) == PLANE:
            require(on_plane is None, "The chamfer meets two flat faces")
            on_plane = (curve, osurf)
        elif solid.k(osurf) == CYLINDER:
            require(on_round is None, "The chamfer meets two round faces")
            on_round = (curve, osurf)
        else:
            raise Refused("The chamfer meets a face of a kind this writer cannot follow")
    require(on_plane and on_round, "The chamfer is not between a flat face and a round face")
    (pc, plane), (rc, cyl) = on_plane, on_round
    require(abs(abs(ps._dot(rounds._unit(solid.get(plane, "normal")), axis)) - 1.) <= 1e-12 and
            abs(abs(ps._dot(rounds._unit(solid.get(cyl, "axis")), axis)) - 1.) <= 1e-12,
            "The chamfer's faces are not on its axis")
    level = ps._dot(solid.get(plane, "pvec"), axis)
    return cone, pc, rc, solid.get(cyl, "radius"), level, axis


def plan(solid, oid, old, new, distance_on):
    """{index: {field: value}} for the chamfer at `new` radians, its distance along `distance_on` ('flat'/'round')."""
    faces = rounds._feature_faces(solid, oid)
    require(faces, "The chamfer has no faces in the solid")
    changes = {}
    for face in faces:
        for index, values in _plan_one(solid, face, old, new, distance_on).items():
            require(index not in changes or changes[index] == values, "Two chamfered edges share geometry")
            changes[index] = values
    return changes


def _plan_one(solid, face, old, new, distance_on):
    cone, pc, rc, R, level, axis = parts(solid, face)
    a = solid.get(pc, "radius") - R                                   # leg along the flat face (signed)
    b = ps._dot(solid.get(rc, "centre"), axis) - level                # leg along the round face (signed)
    if distance_on == "flat":
        require(abs(abs(b) - abs(a) * tan(old)) <= 1e-9, "The chamfer's legs do not fit its distance along the flat face")
        a2, b2 = a, (1. if b > 0 else -1.) * abs(a) * tan(new)
    else:
        require(abs(abs(a) - abs(b) * tan(old)) <= 1e-9, "The chamfer's legs do not fit its distance along the round face")
        a2, b2 = (1. if a > 0 else -1.) * abs(b) * tan(new), b
    L = sqrt(a2 * a2 + b2 * b2)
    move = rounds._mul(axis, b2 - b)
    changes = {solid.i(pc): {"radius": R + a2}, solid.i(rc): {"centre": rounds._add(solid.get(rc, "centre"), move)}}
    anchor = solid.get(cone, "pvec")
    rho = solid.get(cone, "radius")
    if abs(rho - R) <= 1e-12 and ps._norm(ps._sub(anchor, solid.get(rc, "centre"))) <= 1e-12:
        cone_change = {"pvec": rounds._add(anchor, move)}
    else:
        require(abs(rho - solid.get(pc, "radius")) <= 1e-12 and ps._norm(ps._sub(anchor, solid.get(pc, "centre"))) <= 1e-12,
                "The chamfer's cone is anchored where this writer does not expect")
        cone_change = {"radius": R + a2}
    cone_change.update(sin_half_angle=abs(a2) / L, cos_half_angle=abs(b2) / L)
    changes[solid.i(cone)] = cone_change
    # corners on the two circles: radially on the flat face, along the axis on the round one
    for curve, f in ((pc, "flat"), (rc, "round")):
        for geometry, vertex in solid.incidences():
            if geometry != solid.i(curve):
                continue
            point = solid.node(solid.get(solid.nodes[vertex], "point"))
            p = solid.get(point, "pvec")
            if f == "round":
                q = rounds._add(p, move)
            else:
                c = solid.get(pc, "centre")
                q = rounds._add(c, rounds._mul(ps._sub(p, c), (R + a2) / solid.get(pc, "radius")))
            changes[solid.i(point)] = {"pvec": q}
    return changes


def turned(raw, oid, old, new, distance_on, codec, xt):
    graph = codec["decode"](xt, raw)
    require(graph.encode(xt) == raw, "The saved solid does not round-trip exactly")
    before = rounds.Local(graph)
    pairs = ps.checked_pairs(before)
    changes = plan(before, oid, old, new, distance_on)
    rounds.stays(before, changes)
    copy = codec["decode"](xt, raw)
    after = rounds.Local(copy)
    rounds.apply(after, changes)
    require(ps.consistent(after, pairs) <= ps.TOL, "A point leaves a face or edge it was on")
    rounds.edges_hold(before, after, changes)
    data = copy.encode(xt)
    back = codec["decode"](xt, data)
    require(back.nodes == copy.nodes, "The turned chamfer failed typed readback")
    return data, after, changes


def rewrite(data, name, new, *, accept=None, codecs=None, distance_on=None):
    """The source part with chamfer `name` at `new` radians. Returns (bytes, details)."""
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
    tree = _tree(data)
    feature = find_feature(streams[rounds.HISTORY], version, name, tree)
    require(isfinite(new) and 1. * DEGREE <= new <= 89. * DEGREE and abs(new - feature.angle) > 1e-12,
            "Unsupported new angle")
    active, tail = ps.split_partition(streams[rounds.PARTITION])
    if tail:
        _, rest = ps.split_partition(tail)
        require(not rest, "Unexpected extra solid frames")
    options = [distance_on] if distance_on else ["flat", "round"]
    found, last = [], None
    for option in options:
        try:
            raw, solid, changes = turned(active, feature.object_id, feature.angle, new, option, graph_codec, xt)
        except Refused as exc:
            last = exc
            continue
        if accept is None or accept(solid):
            found.append((option, raw, solid, changes))
    if not found and last is not None and accept is None:
        raise last
    require(len(found) == 1, "The new chamfer does not match the shape FreeCAD rebuilt" if accept else
            "Which face carries the chamfer's distance is not known without FreeCAD's rebuilt shape")
    option, raw, solid, changes = found[0]
    old_box = ps.model_box(streams)
    before = rounds.Local(graph_codec["decode"](xt, active))
    box = rounds.bounds(old_box, before, solid, changes)
    replacements = ps.write_bounds(streams, old_box, box) if box != tuple(old_box) else {}
    replacements[rounds.PARTITION] = ps.frame(raw)
    if rounds.KEYWORDS in streams:
        replacements[rounds.KEYWORDS] = write_keywords(streams[rounds.KEYWORDS], feature, new)
    replacements[rounds.HISTORY] = write_history(streams[rounds.HISTORY], feature, new)
    result = archive_codec["rewrite_archive"](archive, replacements, relocate=True)
    if rounds.DISPLAY in archive.streams:
        from .native_archive_cache import omit_display
        result = omit_display(archive_codec, archive_codec["parse_archive"](result))
    reads_back(tree, _tree(result), name, new)
    details = {"feature": name, "old": feature.angle, "new": new, "copies": len(feature.copies),
               "distance_on": option, "version": version}
    return result, details


def reads_back(old, new, name, value):
    require(old and old.get("features"), "The part's history cannot be read")
    require(new and (new.get("errors") or []) == (old.get("errors") or []), "The written history does not read back")
    a, b = old["features"], new["features"]
    require([f.get("name") for f in a] == [f.get("name") for f in b], "The written history lists other features")
    for f, g in zip(a, b):
        if f.get("name") == name:
            require(g.get("angle") is not None and abs(g["angle"] - value) <= 1e-12, "The written angle does not read back")
            require(g.get("distance") == f.get("distance"), "The written distance changed")
            continue
        require(all(f.get(key) == g.get(key) for key in rounds.SIZES + ("thickness", "angle", "distance")),
                "%s's size changed in the history" % f.get("name"))
