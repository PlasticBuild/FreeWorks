# SPDX-License-Identifier: LGPL-2.1-or-later
"""Cut-Extrude Blind -> Through All of a SOLIDWORKS part, solid side, written without SOLIDWORKS (cutthrough-050).

A blind pocket is straight walls along the cut direction and a flat floor. Cut Through All, the floor is gone and
the walls run on to the face the cut leaves the part by (its exit face, a plane square to the cut direction). In the
solid that is: the floor's loop of edges moves along the cut direction onto the exit plane and becomes a new inner
loop (a hole) of the exit face, and the floor face, its surface and its attributes are removed. The fins keep their
order: the loop that went round the floor (seen from inside the pocket) goes the other way round seen from outside
the exit face, which is how an inner loop must run. Nothing else changes.

Only closed pockets: every edge of the floor is shared with a wall of the same cut, walls are planes along the cut
direction or cylinders with their axis along it, the floor has one loop. The exit face is the nearest plane facing
the cut direction past the floor; no corner of the part may lie inside the pocket's run between floor and exit, and
the caller's shape check against FreeCAD's rebuilt Body (and the history read-back) decides the rest."""
from math import atan2, cos, pi, sin
import re
from struct import pack

from . import native_pad_stretch as ps
from . import native_round_edit as rounds
from .native_pad_stretch import Refused, require  # noqa: F401  (Refused is part of this module's interface)

POINT, LINE, CIRCLE, PLANE, CYLINDER = 29, 30, 31, 50, 51
TOL = ps.TOL


def _ref(solid, node, field):
    return solid.node(solid.get(node, field))


def pocket(solid, oid):
    """(floor faces, wall faces, unit cut direction into the part). A cut of several closed outlines has a floor in
    each pocket. Every plane direction of the cut is tried: the floors are the planes square to it, facing back out of
    the cut, and every edge round them must be shared with a wall of the cut."""
    faces = rounds._feature_faces(solid, oid)
    require(faces, "The cut has no faces in the solid")
    planes = [f for f in faces if solid.k(_ref(solid, f, "surface")) == PLANE]
    last = "The cut has no flat floor square to straight walls"
    for f in planes:
        c = rounds._mul(outward_normal(solid, f), -1.)
        floors = [g for g in planes if abs(ps._dot(outward_normal(solid, g), c) + 1.) <= 1e-12]
        walls = [g for g in faces if not any(g is h for h in floors)]
        if not all(_along(solid, g, c) for g in walls):
            continue
        ids = {id(g) for g in walls}
        try:
            for floor in floors:
                require(len(list(solid.face_loops(floor))) == 1, "A pocket's floor has islands")
                for fin, edge, curve, other, osurf in rounds._neighbours(solid, floor):
                    require(other is not None and id(other) in ids, "The pocket is open at the side, or its floor "
                            "meets another feature's face")
                    require(curve is not None and solid.k(curve) in (LINE, CIRCLE),
                            "An edge of the floor is not a line or circle")
        except Refused as exc:
            last = str(exc)
            continue
        return floors, walls, c
    raise Refused(last)


def _along(solid, face, d):
    s = _ref(solid, face, "surface")
    if solid.k(s) == PLANE:
        return abs(ps._dot(rounds._unit(solid.get(s, "normal")), d)) <= 1e-12
    if solid.k(s) == CYLINDER:
        return abs(abs(ps._dot(rounds._unit(solid.get(s, "axis")), d)) - 1.) <= 1e-12
    return False


def outward_normal(solid, face):
    s = _ref(solid, face, "surface")
    n = rounds._unit(solid.get(s, "normal"))
    if (solid.get(face, "sense") == "-") != (solid.get(s, "sense") == "-"):
        n = rounds._mul(n, -1.)
    return n


def outline(solid, face):
    """The face's loops as point lists: corners, and points round circles that are whole edges."""
    loops = []
    for loop in solid.face_loops(face):
        pts = []
        for fin in solid.fins(loop):
            v = _ref(solid, fin, "vertex")
            if v is not None:
                pts.append(solid.point(v))
            edge = _ref(solid, fin, "edge")
            curve = _ref(solid, edge, "curve")
            if curve is not None and solid.k(curve) == CIRCLE:
                c, r = solid.get(curve, "centre"), solid.get(curve, "radius")
                x = rounds._unit(solid.get(curve, "x_axis"))
                y = ps._cross(rounds._unit(solid.get(curve, "normal")), x)
                if v is None:
                    angles = [2 * pi * i / 32 for i in range(32)]
                else:       # the arc to the next fin's corner, the way the fin runs round the circle
                    end = solid.point(_ref(solid, _ref(solid, fin, "forward"), "vertex"))
                    a0, a1 = (atan2(ps._dot(ps._sub(q, c), y), ps._dot(ps._sub(q, c), x)) for q in (pts[-1], end))
                    ccw = (solid.get(fin, "sense") == "+") == (solid.get(curve, "sense") != "-")
                    span = (a1 - a0) % (2 * pi) if ccw else -((a0 - a1) % (2 * pi))
                    angles = [a0 + span * i / 16 for i in range(1, 16)]
                pts.extend(rounds._add(c, rounds._add(rounds._mul(x, r * cos(a)), rounds._mul(y, r * sin(a))))
                           for a in angles)
        require(len(pts) >= 3, "A face outline has too few points to place")
        loops.append(pts)
    return loops


def _inside(p, loops, u, w):
    """p inside the region the loops bound (even-odd; all projected on the plane spanned by u, w)."""
    x, y = ps._dot(p, u), ps._dot(p, w)
    inside = False
    for poly in loops:
        q = [(ps._dot(a, u), ps._dot(a, w)) for a in poly]
        for (x1, y1), (x2, y2) in zip(q, q[1:] + q[:1]):
            if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
                inside = not inside
    return inside


def exit_face(solid, floor, walls, c):
    """(exit face, run t): the nearest plane facing c past the floor whose outline holds the pocket's."""
    base = ps._dot(solid.get(_ref(solid, floor, "surface"), "pvec"), c)
    pocket_loops = outline(solid, floor)
    u = rounds._unit(ps._cross(c, [1., 0., 0.] if abs(c[0]) < .9 else [0., 1., 0.]))
    w = ps._cross(c, u)
    found = []
    for f in solid.faces():
        s = _ref(solid, f, "surface")
        if solid.k(s) != PLANE or abs(ps._dot(outward_normal(solid, f), c) - 1.) > 1e-12:
            continue
        t = ps._dot(solid.get(s, "pvec"), c) - base
        if t <= TOL:
            continue
        loops = outline(solid, f)
        if all(_inside(p, loops, u, w) for p in pocket_loops[0]) and \
                not any(_inside(q, pocket_loops, u, w) for poly in loops for q in poly):
            found.append((t, f))
    require(found, "The pocket would not come out through one flat face below it")
    t, face = min(found, key=lambda x: x[0])
    # no corner of the part inside the run between floor and exit
    for n in solid.nodes.values():
        if solid.k(n) == POINT:
            p = solid.get(n, "pvec")
            h = ps._dot(p, c) - base
            if TOL < h < t - TOL:
                require(not _inside(p, pocket_loops, u, w), "Another feature lies in the pocket's way through the part")
    return face, t


def _removed_attributes(graph, identities):
    """The attribute nodes (and their integer payloads) owned by the given nodes."""
    out = set()
    for identity in identities:
        node = graph.nodes[identity]
        if "attributes_groups" not in {f[0] for f in graph.schemas[node.kind].fields}:
            continue
        pointer = graph.value(node, "attributes_groups").target
        while pointer:
            attr = graph.nodes[pointer]
            require(pointer not in out and attr.kind == 81 and graph.value(attr, "owner").target == identity,
                    "A floor attribute is shared or has an unexpected owner")
            out.add(pointer)
            for value in graph.value(attr, "fields"):
                if value.target:
                    require(graph.nodes[value.target].kind in (82, 83), "A floor attribute holds an unexpected value")
                    out.add(value.target)
            pointer = graph.value(attr, "next").target
    return out


def delete(graph, removed):
    """Remove nodes and repair every list that ran through them (as native_patterned_cut_topology.remove does)."""
    from .native_patterned_cut_topology import HEADS, LINKS, assign, repair_attribute_directory
    for node in list(graph.nodes.values()):
        if node.kind == 74 and node.identity.target not in removed:
            repair_attribute_directory(graph, node, removed)
    links = dict(LINKS)
    links[14] = links[14] + ("next_on_surface", "previous_on_surface")
    links[81] = links[81] + ("next", "previous")
    for identity, node in graph.nodes.items():
        if identity in removed:
            continue
        for (field, kind, *_), value in zip(graph.schemas[node.kind].fields, node.values):
            if kind != "p":
                continue
            if isinstance(value, list):
                require(not any(item.target in removed for item in value), "An index still refers to the floor")
                continue
            if value.target not in removed:
                continue
            step = HEADS.get((node.kind, field))
            if step is None and field in links.get(node.kind, ()):
                step = field
            if step is None and (node.kind, field) == (12, "boundary_surface"):
                step = "next"
            require(step is not None, "Unexpected link to the floor (%s of type %d)" % (field, node.kind))
            target, seen = value.target, set()
            while target in removed:
                require(target not in seen, "The floor's links are cyclic")
                seen.add(target)
                target = graph.value(graph.nodes[target], step).target
            assign(graph, node, field, target)
    for identity in removed:
        del graph.nodes[identity]


def through(raw, oid, codec, xt):
    """(raw Parasolid, Local solid, details) of the active solid with the cut's pocket run through the part."""
    from .native_patterned_cut_topology import assign
    graph = codec["decode"](xt, raw)
    require(graph.encode(xt) == raw, "The saved solid does not round-trip exactly")
    before = rounds.Local(graph)
    floors, walls, c = pocket(before, oid)
    plans = [(floor,) + exit_face(before, floor, walls, c) for floor in floors]
    moved, gone, exits = set(), set(), []
    for floor, face, t in plans:
        exits.append(t)
        move = rounds._mul(c, t)
        loop, = list(before.face_loops(floor))
        # geometry: the floor's edges and corners move along the cut onto the exit plane
        for fin in before.fins(loop):
            edge = _ref(before, fin, "edge")
            curve = _ref(before, edge, "curve")
            field = "pvec" if before.k(curve) == LINE else "centre"
            if before.i(curve) not in moved:
                moved.add(before.i(curve))
                graph.set_value(curve, field, rounds._add(before.get(curve, field), move))
            v = _ref(before, fin, "vertex")
            if v is not None:
                point = _ref(before, v, "point")
                if before.i(point) not in moved:
                    moved.add(before.i(point))
                    graph.set_value(point, "pvec", rounds._add(before.get(point, "pvec"), move))
        # topology: the loop joins the exit face as a hole; the floor, its surface and their attributes go
        require(graph.value(loop, "next").target == 0, "The floor's loop list is longer than one")
        graph.set_value(loop, "face", type(graph.value(loop, "face"))(before.i(face)))
        tail = face
        while graph.value(graph.nodes[before.i(tail)] if tail is face else tail,
                          "loop" if tail is face else "next").target:
            tail = graph.nodes[graph.value(tail, "loop" if tail is face else "next").target]
        assign(graph, tail, "loop" if tail is face else "next", before.i(loop))
        surface = _ref(before, floor, "surface")
        require(graph.value(surface, "owner").target == before.i(floor) and
                graph.value(floor, "next_on_surface").target == 0 and
                graph.value(floor, "previous_on_surface").target == 0, "The floor's plane is shared with another face")
        gone |= {before.i(floor), before.i(surface)}
    gone |= _removed_attributes(graph, gone)
    delete(graph, gone)
    data = graph.encode(xt)
    back = codec["decode"](xt, data)
    require(back.nodes == graph.nodes, "The opened solid failed typed readback")
    after = rounds.Local(back)
    check(after)
    return data, after, {"exits": exits, "removed": len(gone), "moved": len(moved), "floors": len(floors)}


def check(solid):
    """The opened solid holds together: every fin's loop, edge and partner agree, every corner is on its faces."""
    for face in solid.faces():
        for loop in solid.face_loops(face):
            require(_ref(solid, loop, "face") is face, "A loop names another face")
            for fin in solid.fins(loop):
                other = _ref(solid, fin, "other")
                require(other is not None and _ref(solid, other, "other") is fin and
                        _ref(solid, other, "edge") is _ref(solid, fin, "edge") and
                        _ref(solid, fin, "loop") is loop, "A fin does not pair up")
                require(_ref(solid, other, "loop") is not loop or
                        solid.get(fin, "sense") != solid.get(other, "sense"), "An edge runs the same way twice")
    pairs = solid.incidences()
    worst = ps.consistent(solid, pairs)
    require(worst <= TOL, "A corner is off one of its faces or edges (%.3g m)" % worst)


# ---------------------------------------------------------------------------------------------- history
FEATURE = re.compile(r"Cut-Extrude\d+$")


def end_spec(history, name):
    """(object id, end-spec offset, dimension start, dimension end) of the named one-direction Blind Cut-Extrude.

    SOLIDWORKS's own Blind -> Through All (featcap-04 job 38, both pockets) changed the cut's end spec from code 0
    followed by its depth dimension (D1, an inline dimension object) to code 1 with no dimension: the dimension is
    removed up to the four zero bytes that open the record's traversal block, which both forms share."""
    from .sldtree import operations as ops
    from .sldtree.archive import read_names
    require(FEATURE.match(name or ""), "Not a Cut-Extrude")
    owners = sorted((r.offset, r.value, r.object_id) for r in read_names(history)
                    if r.object_id is not None and isinstance(r.value, str))
    rows = [i for i, row in enumerate(owners) if row[1] == name]
    require(len(rows) == 1, "The feature %s is not in the history once" % name)
    i = rows[0]
    start, _, oid = owners[i]
    end = owners[i + 1][0] if i + 1 < len(owners) else len(history)
    found = []
    for at in range(start, end):
        if ops._end_spec_header(history, at) is None or ops._u32(history, at + 18) not in (0, 1, 2, 3, 4, 5, 6, 9):
            continue
        decoded = ops._decode_end_spec(history, at, end)
        if decoded is not None:
            found.append((at, decoded))
    require(len(found) == 1, "%s's end condition is not read once" % name)
    at, (value, issue) = found[0]
    require(issue is None and value.get("end") == "blind" and not value.get("both_directions") and
            "end2" not in value, "%s is not a one-direction Blind cut" % name)
    require(ops._u32(history, at + 18) == 0 and ops._u32(history, at + 22) == 0, "Unexpected Blind end spec")
    head = ops._dimension_child(history, at + 26)
    require(head is not None, "%s's depth dimension is not where it is expected" % name)
    tails = [p for p in range(head, end - 74) if history[p:p + 4] == b"\0\0\0\0" and ops._traversal_body_from(history, p + 4)]
    require(tails, "%s's record has no traversal block after its depth" % name)
    return oid, at, at + 26, tails[0]


def write_history(history, at, dim_start, dim_end):
    return history[:at + 18] + pack("<I", 1) + history[at + 22:dim_start] + history[dim_end:]


def write_keywords(keywords, oid, name):
    """The cut's KeyWords entry loses its D1 (SOLIDWORKS's own edit leaves the element empty and self-closing)."""
    head = re.escape((' id="%d" Name="%s"' % (oid, name)).encode())
    pattern = rb"(<([A-Za-z]+)" + head + rb'[^>/]*)><Dimension Name="D1">[^<]*</Dimension></\2>'
    found = list(re.finditer(pattern, keywords))
    if len(found) != 1:
        return keywords
    return keywords[:found[0].start()] + found[0][1] + b"/>" + keywords[found[0].end():]


def rewrite(data, name, *, accept=None, codecs=None):
    """The source part with Cut-Extrude `name` changed from Blind to Through All. Returns (bytes, details).

    `accept(solid)` is the caller's check against FreeCAD's rebuilt Body; the written solid must pass it."""
    from .sw2fc import xt
    from .native_history_levels import _tree
    if codecs is None:
        from .native_body_position import codecs as load
        codecs = load()
    archive_codec, graph_codec = codecs
    archive = archive_codec["parse_archive"](data)
    streams = {key: member.expanded for key, member in archive.streams.items()}
    require(sum(key.endswith("-ResolvedFeatures") for key in streams) == 1 and rounds.PARTITION in streams,
            "Expected one configuration")
    oid, at, dim_start, dim_end = end_spec(streams[rounds.HISTORY], name)
    active, tail = ps.split_partition(streams[rounds.PARTITION])
    if tail:
        _, rest = ps.split_partition(tail)
        require(not rest, "Unexpected extra solid frames")
    raw, solid, details = through(active, oid, graph_codec, xt)
    require(accept is None or accept(solid), "The cut through does not match the shape FreeCAD rebuilt")
    replacements = {rounds.PARTITION: ps.frame(raw),
                    rounds.HISTORY: write_history(streams[rounds.HISTORY], at, dim_start, dim_end)}
    if rounds.KEYWORDS in streams:
        replacements[rounds.KEYWORDS] = write_keywords(streams[rounds.KEYWORDS], oid, name)
    result = archive_codec["rewrite_archive"](archive, replacements, relocate=True)
    if rounds.DISPLAY in archive.streams:
        from .native_archive_cache import omit_display
        result = omit_display(archive_codec, archive_codec["parse_archive"](result))
    reads_back(_tree(data), _tree(result), name)
    details.update(feature=name, removed_bytes=dim_end - dim_start)
    return result, details


def _errors(tree):
    """The reader's diagnostics without the history offsets they name (removing the depth moves later records)."""
    return [(re.sub(r"\d+", "#", e.get("where", "")), e.get("error")) for e in tree.get("errors") or []]


def reads_back(old, new, name):
    """Refused unless the tree reader reads the written part as the source with `name` cut Through All."""
    require(old and old.get("features"), "The part's history cannot be read")
    require(new and _errors(new) == _errors(old), "The written history does not read back")
    a, b = old["features"], new["features"]
    require([f.get("name") for f in a] == [f.get("name") for f in b], "The written history lists other features")
    for f, g in zip(a, b):
        if f.get("name") == name:
            require(not g.get("dimensions") and "depth" not in g, "The cut's depth is still in the history")
            require(g.get("end") == "through_all" and not g.get("both_directions") and "end2" not in g and
                    g.get("reverse") == f.get("reverse"), "The written end condition does not read back")
            require(g.get("parents") == f.get("parents") and
                    (g.get("sketch") or {}).get("segments") == (f.get("sketch") or {}).get("segments"),
                    "The cut's sketch changed in the history")
            continue
        require(all(f.get(key) == g.get(key) for key in rounds.SIZES + ("end", "end2", "thickness")),
                "%s changed in the history" % f.get("name"))
        require((f.get("sketch") or {}).get("segments") == (g.get("sketch") or {}).get("segments") and
                (f.get("sketch") or {}).get("to_model") == (g.get("sketch") or {}).get("to_model"),
                "%s's sketch changed in the history" % f.get("name"))
