# SPDX-License-Identifier: LGPL-2.1-or-later
"""Spacing of a one-direction Linear Pattern of a SOLIDWORKS part, written without SOLIDWORKS (lpspacing-050).

Each instance of a linear pattern is its seed moved i spacings along the pattern direction. At a new spacing,
instance i moves a further i x (new - old) along that direction and nothing else of the solid changes: the faces the
pattern made, their edges and corners are carried whole, so every face they sit on must contain the direction (the
check that every point stays on its faces and edges proves it). The instance number of each group of connected
pattern faces comes from the solid itself: a cylinder or cone of the group is the same surface as one of the seed's,
moved along the direction by a whole number of spacings.

In the history, the spacing and its stored copies take the new value. SOLIDWORKS's own Linear Pattern edit
(featcap-01 job 32, spacing 12 -> 15 mm) changed the spacing scalar and its five copies after it, and left one
copy before it at the value the pattern was made with; this writer does the same. Patterns in two directions, with
skipped instances, or whose instances are not found as described are refused. The caller checks the result against
FreeCAD's rebuilt Body (native_pattern_spacing_save)."""
from dataclasses import dataclass
from math import isfinite
import re
from struct import pack_into, unpack_from

from . import native_pad_stretch as ps
from . import native_round_edit as rounds
from .native_pad_stretch import Refused, require  # noqa: F401  (Refused is part of this module's interface)

FEATURE = re.compile(r"LPattern\d+$")
LINE, CIRCLE, ELLIPSE, INTERSECTION = 30, 31, 32, 38
PLANE, CYLINDER, CONE, SPHERE, TORUS = 50, 51, 52, 53, 54
TOL = ps.TOL


@dataclass(frozen=True)
class Feature:
    name: str
    object_id: int
    d: int                  # offset of the spacing scalar
    value: float            # spacing, metres
    count: int
    copies: tuple           # ((offset, sign), ...)


def _tree_row(tree, name):
    rows = [f for f in (tree or {}).get("features") or [] if f.get("name") == name]
    require(len(rows) == 1, "The tree reader does not list %s once" % name)
    return rows[0]


def find_feature(history, version, name, tree):
    """The named Linear Pattern, its first-direction spacing and the stored copies SOLIDWORKS changes with it."""
    from .sldtree.archive import read_names, read_scalars
    require(FEATURE.match(name or ""), "Not a Linear Pattern")
    row = _tree_row(tree, name)
    require(row.get("type") == "LPattern", "Not a Linear Pattern")
    require(int(row.get("D2TotalInstances") or 1) == 1, "Only a pattern in one direction can be written")
    require(not row.get("skipped_cells") and not row.get("seed_only"), "A pattern with skipped instances")
    count = int(row.get("D1TotalInstances") or 0)
    spacing = row.get("D1Spacing")
    require(count >= 2 and spacing, "The pattern's count or spacing is not read")
    names = read_names(history)
    owners = [r for r in names if r.object_id is not None and isinstance(r.value, str)]
    rows = [r for r in owners if r.value == name]
    require(len(rows) == 1, "The feature %s is not in the history once" % name)
    head = rows[0]
    following = min([r.offset for r in owners if r.offset > head.offset] or [len(history)])
    value = spacing / 1000.
    scalars = [s for s in read_scalars(history, names, sw_version=version) if head.offset < s.offset < following
               and abs(s.value - value) <= 1e-12 * max(1., value)]
    require(len(scalars) == 1, "%s has no single stored spacing" % name)
    value = scalars[0].value
    require(isfinite(value) and 1e-7 <= value <= 10., "Unexpected spacing of %s" % name)
    tol = 1e-12 * max(1., value)
    copies = []
    for at in range(scalars[0].offset, following - 7):
        v, = unpack_from("<d", history, at)
        for sign in (1, -1):
            if abs(v - sign * value) <= tol:
                copies.append((at, sign))
    require(copies and copies[0][0] == scalars[0].offset, "%s has an unexpected record" % name)
    return Feature(name, head.object_id, scalars[0].offset, value, count, tuple(copies))


def write_history(history, feature, new):
    out = bytearray(history)
    tol = 1e-12 * max(1., feature.value)
    for offset, sign in feature.copies:
        require(abs(unpack_from("<d", history, offset)[0] - sign * feature.value) <= tol, "Stale spacing copy")
        pack_into("<d", out, offset, sign * new)
    return bytes(out)


def write_keywords(keywords, feature, new):
    """The keyword index shows the spacing as a D3 dimension of the pattern (when it lists it)."""
    head = (' id="%d" Name="%s"' % (feature.object_id, feature.name)).encode()
    found = list(re.finditer(rb"<[A-Za-z]+" + re.escape(head) + rb'[^>]*>(?:<Dimension Name="D[0-9]+">[^<]*'
                             rb'</Dimension>)*?<Dimension Name="D3">(-?[0-9.]+)', keywords))
    if len(found) != 1:
        return keywords
    from decimal import Decimal, ROUND_HALF_UP
    text = found[0][1].decode()
    places = len(text.partition(".")[2])
    value = Decimal(repr(new * 1000.)).quantize(Decimal(1).scaleb(-max(places, 2)), rounding=ROUND_HALF_UP).normalize()
    a, b = found[0].span(1)
    return keywords[:a] + format(value, "f").encode() + keywords[b:]


# ---------------------------------------------------------------------------------------------- geometry
def _groups(solid, faces):
    """Connected groups of the pattern's faces (one per instance, unless instances touch)."""
    ids = {id(f): f for f in faces}
    seen, out = set(), []
    for f in faces:
        if id(f) in seen:
            continue
        group, todo = [], [f]
        seen.add(id(f))
        while todo:
            g = todo.pop()
            group.append(g)
            for fin, edge, curve, other, osurf in rounds._neighbours(solid, g):
                if other is not None and id(other) in ids and id(other) not in seen:
                    seen.add(id(other))
                    todo.append(other)
        out.append(group)
    return out


def _axis_shift(solid, s, seed):
    """The move that takes seed surface `seed` onto `s` (same kind, axis and size), square to the axis; None if they
    are not the same surface moved."""
    k = solid.k(s)
    if k != solid.k(seed) or k not in (CYLINDER, CONE):
        return None
    a, b = rounds._unit(solid.get(s, "axis")), rounds._unit(solid.get(seed, "axis"))
    if ps._norm(ps._sub(a, b)) > 1e-9:
        return None
    if abs(solid.get(s, "radius") - solid.get(seed, "radius")) > TOL:
        return None
    if k == CONE and any(abs(solid.get(s, f) - solid.get(seed, f)) > 1e-12
                         for f in ("sin_half_angle", "cos_half_angle")):
        return None
    v = ps._sub(solid.get(s, "pvec"), solid.get(seed, "pvec"))
    along = ps._dot(v, a)
    if k == CONE and abs(along) > TOL:      # a cone's pvec is where its radius is stored: it may not slide
        return None
    return ps._sub(v, rounds._mul(a, along))


def instances(solid, feature):
    """[(group of faces, instance number)] and the unit direction, found from the solid alone."""
    faces = rounds._feature_faces(solid, feature.object_id)
    require(faces, "The pattern has no faces in the solid")
    fids = {id(f) for f in faces}
    seeds = [solid.node(solid.get(f, "surface")) for f in solid.faces() if id(f) not in fids]
    out, direction = [], None
    for group in _groups(solid, faces):
        shifts = []
        for f in group:
            s = solid.node(solid.get(f, "surface"))
            if solid.k(s) not in (CYLINDER, CONE):
                continue
            found = [t for t in (_axis_shift(solid, s, seed) for seed in seeds) if t is not None and ps._norm(t) > TOL]
            ns = [ps._norm(t) / feature.value for t in found]
            found = [t for t, n in zip(found, ns) if abs(n - round(n)) <= 1e-9 and 1 <= round(n) < feature.count]
            if len(found) == 1:
                shifts.append(found[0])
        require(shifts, "An instance of the pattern has no round face to place it by")
        t = shifts[0]
        require(all(ps._norm(ps._sub(u, t)) <= TOL for u in shifts), "An instance's faces disagree on where it is")
        d = rounds._unit(t)
        if direction is None:
            direction = d
        require(ps._norm(ps._sub(d, direction)) <= 1e-9, "The instances do not lie along one direction")
        out.append((group, int(round(ps._norm(t) / feature.value))))
    numbers = sorted(n for _, n in out)
    require(numbers == list(range(1, feature.count)), "The pattern's instances are not 1 to %d (%s)"
            % (feature.count - 1, numbers))
    return out, direction


def plan(solid, feature, new):
    """{geometry index: {field: value}}: every surface, curve and point of instance i moved i x (new - old)."""
    found, d = instances(solid, feature)
    changes, owner = {}, {}
    step = new - feature.value

    def move(node, n):
        index = solid.i(node)
        require(owner.setdefault(index, n) == n, "Two instances share geometry")
        if index in changes:
            return
        k = solid.k(node)
        shift = rounds._mul(d, n * step)
        if k == 29:
            changes[index] = {"pvec": rounds._add(solid.get(node, "pvec"), shift)}
        elif k in (LINE, PLANE, CYLINDER, CONE):
            changes[index] = {"pvec": rounds._add(solid.get(node, "pvec"), shift)}
        elif k in (CIRCLE, ELLIPSE, SPHERE, TORUS):
            changes[index] = {"centre": rounds._add(solid.get(node, "centre"), shift)}
        else:
            raise Refused("An instance has geometry this writer cannot move (Parasolid type %d)" % k)

    groups = {}
    for group, n in found:
        for f in group:
            move(solid.node(solid.get(f, "surface")), n)
            for fin, edge, curve, other, osurf in rounds._neighbours(solid, f):
                require(curve is not None, "An instance edge has no curve")
                move(curve, n)
                groups.setdefault(n, set()).add(solid.i(curve))
                for vertex in solid.edge_vertices(edge):
                    move(solid.node(solid.get(vertex, "point")), n)
                    groups[n].add(solid.i(solid.node(solid.get(vertex, "point"))))
    return changes, groups


def _apart(before, after, groups):
    """Instances that did not touch must not touch after the move (their extents, with the seed's, stay apart)."""
    def box(solid, indices):
        lo, hi = rounds.extent(solid, {i: None for i in indices})
        return lo, hi

    def overlap(a, b):
        return all(a[0][k] <= b[1][k] + TOL and b[0][k] <= a[1][k] + TOL for k in range(3))
    keys = sorted(groups)
    for x in range(len(keys)):
        for y in range(x + 1, len(keys)):
            a, b = groups[keys[x]], groups[keys[y]]
            if not overlap(box(before, a), box(before, b)):
                require(not overlap(box(after, a), box(after, b)), "At the new spacing two instances would meet")


def moved(raw, feature, new, codec, xt):
    graph = codec["decode"](xt, raw)
    require(graph.encode(xt) == raw, "The saved solid does not round-trip exactly")
    before = rounds.Local(graph)
    pairs = ps.checked_pairs(before)
    changes, groups = plan(before, feature, new)
    rounds.stays(before, changes)
    copy = codec["decode"](xt, raw)
    after = rounds.Local(copy)
    rounds.apply(after, changes)
    require(ps.consistent(after, pairs) <= TOL, "A point leaves a face or edge it was on")
    rounds.edges_hold(before, after, changes)
    _apart(before, after, groups)
    data = copy.encode(xt)
    back = codec["decode"](xt, data)
    require(back.nodes == copy.nodes, "The moved solid failed typed readback")
    return data, after, changes


def rewrite(data, name, new, *, accept=None, codecs=None):
    """The source part with Linear Pattern `name` at `new` metres spacing. Returns (bytes, details)."""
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
    require(isfinite(new) and 1e-7 <= new <= 10. and abs(new - feature.value) > 1e-12, "Unsupported new spacing")
    active, tail = ps.split_partition(streams[rounds.PARTITION])
    if tail:
        _, rest = ps.split_partition(tail)
        require(not rest, "Unexpected extra solid frames")
    raw, solid, changes = moved(active, feature, new, graph_codec, xt)
    if accept is not None:
        require(accept(solid), "The moved pattern does not match the shape FreeCAD rebuilt")
    old_box = ps.model_box(streams)
    before = rounds.Local(graph_codec["decode"](xt, active))
    box = rounds.bounds(old_box, before, solid, changes)
    # a pattern's instances sit inside the part: one that would reach past its outer size has left the faces it is on
    require(box == tuple(old_box), "At the new spacing an instance would reach past the part's outer size")
    replacements = {}
    replacements[rounds.PARTITION] = ps.frame(raw)
    if rounds.KEYWORDS in streams:
        replacements[rounds.KEYWORDS] = write_keywords(streams[rounds.KEYWORDS], feature, new)
    replacements[rounds.HISTORY] = write_history(streams[rounds.HISTORY], feature, new)
    result = archive_codec["rewrite_archive"](archive, replacements, relocate=True)
    if rounds.DISPLAY in archive.streams:
        from .native_archive_cache import omit_display
        result = omit_display(archive_codec, archive_codec["parse_archive"](result))
    reads_back(tree, _tree(result), name, new)
    details = {"feature": name, "old": feature.value, "new": new, "changed": len(changes),
               "copies": len(feature.copies), "instances": feature.count, "version": version}
    return result, details


def reads_back(old, new, name, value):
    """Refused unless the tree reader reads the written part as the source with the pattern at `value` metres."""
    require(new and (new.get("errors") or []) == (old.get("errors") or []), "The written history does not read back")
    a, b = old["features"], new["features"]
    require([f.get("name") for f in a] == [f.get("name") for f in b], "The written history lists other features")
    for f, g in zip(a, b):
        if f.get("name") == name:
            got = g.get("D1Spacing")
            require(got is not None and abs(got - value * 1000.) <= 1e-6, "The written spacing does not read back")
            require(g.get("D1TotalInstances") == f.get("D1TotalInstances"), "The written count changed")
            continue
        require(all(f.get(key) == g.get(key) for key in rounds.SIZES + ("thickness", "D1Spacing")),
                "%s's size changed in the history" % f.get("name"))
        require((f.get("sketch") or {}).get("segments") == (g.get("sketch") or {}).get("segments") and
                (f.get("sketch") or {}).get("to_model") == (g.get("sketch") or {}).get("to_model"),
                "%s's sketch changed in the history" % f.get("name"))
