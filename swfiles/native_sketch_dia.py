# SPDX-License-Identifier: LGPL-2.1-or-later
"""A circle's diameter in the profile sketch of an Extruded Boss or Cut, written without SOLIDWORKS (post-0.5.0 trial).

Solid part (this file so far): the feature's round side is a cylinder about the circle's centre, square to the
sketch; a new diameter changes that cylinder's radius and the radius of every circle edge on it, and moves any seam
line and vertex on it straight out from the axis. The faces either side (the end faces of a boss or a blind hole, the
face the boss stands on or the hole is cut into) are planes square to the axis and stay where they are; only their
boundary circle grows or shrinks. Refused when anything else on those planes lies in the ring the circle sweeps
(another edge, the part's outer edge), when a neighbouring face is not such a plane, or when other geometry rests
on what changes. In SOLIDWORKS's own edit (featcap-08 job 41, Sketch2 D10 -> D14) these are the only geometry values
that change (the cylinder and its two circles); SOLIDWORKS also renumbers entity ids, which a saved file need not.

History, as SOLIDWORKS writes it (featcap-10 job 43, chain 84: D10 -> 14 -> 20 at the origin, an off-centre D4 -> 6
boss, a D4 -> 3 hole; featcap-08 job 41 D10 -> 14):
- sketch record: every copy of the diameter (exactly the old value) holds the typed value, and the circle's stored
  point (its start = end, one (u, v) pair) goes to the new circle at 17 degrees from the sketch's u axis, whatever
  angle it had (0 -> 17 on a first edit, 17 stays 17). SOLIDWORKS's own trig differs from Python's in the last bit or
  two of those two numbers (<= 5e-18 m);
- feature record: the profile points at D1 + 31 and D1 + 55 hold the circle's u-most point (centre u + radius) along
  the model axis of the sketch's u, and the (-x, z, -y) copy at D1 + 228 its negation; centre + new radius, as
  SOLIDWORKS adds it (0.014 + 0.003 = 0.017, -0.014 + 0.0015 = -0.0125);
- KeyWords: <Dimension Name="D1">&lt;MOD-DIAM&gt;14</Dimension>.
SOLIDWORKS also renumbers entity ids, bumps counters and fills rebuild caches (a cache at feature +95, longer
feature records after a first edit); a saved file needs none of them (as planeoffset-050 and sketchdims-050)."""
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from math import cos, hypot, isfinite, radians, sin
import re
from struct import pack_into, unpack_from

from . import native_extrude_depth as ed
from . import native_pad_stretch as ps
from . import native_round_edit as re_
from .native_pad_stretch import Refused, require  # noqa: F401

LINE, CIRCLE, PLANE, CYLINDER = re_.LINE, re_.CIRCLE, re_.PLANE, re_.CYLINDER
TOL = re_.TOL


def _unit(v):
    return re_._unit(v)


class Radial:
    """Every point keeps its height along the axis and its direction from it; points at radius r0 go to r1."""

    def __init__(self, o, a, r0, r1):
        self.o, self.a, self.r0, self.r1 = list(o), _unit(a), r0, r1

    def split(self, p):
        v = ps._sub(p, self.o)
        h = ps._dot(v, self.a)
        radial = ps._sub(v, re_._mul(self.a, h))
        return h, radial, ps._norm(radial)

    def radius(self, p):
        return self.split(p)[2]

    def point(self, p):
        h, radial, r = self.split(p)
        require(abs(r - self.r0) <= TOL, "A point of the round face is not on its circle")
        return re_._add(re_._add(self.o, re_._mul(self.a, h)), re_._mul(radial, self.r1 / r))

    def on_axis(self, p):
        return self.split(p)[2] <= TOL


def round_faces(solid, oid, centre, axis, r0):
    """The feature's faces on a cylinder about (centre, axis) of radius r0."""
    m = Radial(centre, axis, r0, r0)
    out = []
    for f in solid.faces():
        if ed._producer(solid.graph, solid.i(f)) != oid:
            continue
        surface = solid.node(solid.get(f, "surface"))
        if surface is None or solid.k(surface) != CYLINDER:
            continue
        if (re_._parallel(solid.get(surface, "axis"), m.a) and m.on_axis(solid.get(surface, "pvec")) and
                abs(solid.get(surface, "radius") - r0) <= TOL):
            out.append(f)
    return out


def _ring_clear(solid, face, m, low, high, own_edges):
    """Nothing on a neighbouring plane other than the circle itself lies in the ring low..high about the axis."""
    for fin, edge in ed._face_edges(solid, face):
        if solid.i(edge) in own_edges:
            continue
        curve = solid.node(solid.get(edge, "curve"))
        require(curve is not None, "An edge next to the circle has no curve")
        kind = solid.k(curve)
        if kind == CIRCLE:
            c, r = solid.get(curve, "centre"), solid.get(curve, "radius")
            d = m.radius(c)
            near, far = (abs(d - r), d + r)
        elif kind == LINE:
            ends = [solid.get(solid.node(solid.get(v, "point")), "pvec") for v in solid.edge_vertices(edge)]
            require(len(ends) == 2, "A straight edge next to the circle has no two ends")
            near, far = _segment_range(m, *ends)
        else:
            raise Refused("An edge next to the circle is curved in a way this writer cannot check (type %d)" % kind)
        require(far < low - TOL or near > high + TOL, "The new size would run into another edge of a face next to it")


def _segment_range(m, a, b):
    """(nearest, farthest) distance from the axis to the segment a-b (both in a plane square to the axis)."""
    ha, ra, _ = m.split(a)
    hb, rb, _ = m.split(b)
    d = ps._sub(rb, ra)
    dd = ps._dot(d, d)
    t = 0. if dd <= 1e-30 else max(0., min(1., -ps._dot(ra, d) / dd))
    nearest = ps._norm(re_._add(ra, re_._mul(d, t)))
    return nearest, max(ps._norm(ra), ps._norm(rb))


def plan_circle(solid, oid, centre, axis, r0, r1):
    """{geometry index: {field: value}} for the feature's round side at radius r1 (round_edit's change format)."""
    faces = round_faces(solid, oid, centre, axis, r0)
    require(faces, "No round face of the feature has the old diameter")
    m = Radial(centre, axis, r0, r1)
    fids = {id(f) for f in faces}
    changes = {}

    def put(node, field, value):
        index = solid.i(node)
        old = changes.setdefault(index, {}).get(field)
        if old is not None:
            same = (abs(old - value) <= TOL if isinstance(value, float)
                    else all(abs(x - y) <= TOL for x, y in zip(old, value)))
            require(same, "Two faces would move one point differently")
        changes[index][field] = value

    own_edges = {solid.i(edge) for f in faces for _, edge in ed._face_edges(solid, f)}
    low, high = min(r0, r1), max(r0, r1)
    for face in faces:
        put(solid.node(solid.get(face, "surface")), "radius", r1)
        for fin, edge in ed._face_edges(solid, face):
            curve = solid.node(solid.get(edge, "curve"))
            require(curve is not None, "An edge of the round face has no curve")
            kind = solid.k(curve)
            if kind == CIRCLE:
                require(re_._parallel(solid.get(curve, "normal"), m.a) and m.on_axis(solid.get(curve, "centre")) and
                        abs(solid.get(curve, "radius") - r0) <= TOL, "An edge of the round face is not its circle")
                put(curve, "radius", r1)
            elif kind == LINE:
                require(re_._parallel(solid.get(curve, "direction"), m.a), "An edge of the round face is slanted")
                put(curve, "pvec", m.point(solid.get(curve, "pvec")))
            else:
                raise Refused("An edge of the round face is curved in a way this writer cannot move (type %d)" % kind)
            for vertex in solid.edge_vertices(edge):
                point = solid.node(solid.get(vertex, "point"))
                put(point, "pvec", m.point(solid.get(point, "pvec")))
            other = ed._other_face(solid, fin)
            if other is None or id(other) in fids:
                continue
            surface = solid.node(solid.get(other, "surface"))
            require(surface is not None and solid.k(surface) == PLANE and
                    re_._parallel(solid.get(surface, "normal"), m.a),
                    "A face next to the round side is not flat and square to it")
            _ring_clear(solid, other, m, low, high, own_edges)
    re_._shared(solid, faces, changes)
    return changes


def resized(raw, oid, centre, axis, r0, r1, codec, xt):
    """(raw Parasolid, Solid, changes) of the active solid with the feature's circle at radius r1."""
    graph = codec["decode"](xt, raw)
    require(graph.encode(xt) == raw, "The saved solid does not round-trip exactly")
    before = re_.Local(graph)
    pairs = ps.checked_pairs(before)
    changes = plan_circle(before, oid, centre, axis, r0, r1)
    re_.stays(before, changes)
    copy = codec["decode"](xt, raw)
    after = re_.Local(copy)
    re_.apply(after, changes)
    require(ps.consistent(after, pairs) <= TOL, "A point leaves a face or edge it was on")
    re_.edges_hold(before, after, changes)
    data = copy.encode(xt)
    require(codec["decode"](xt, data).nodes == copy.nodes, "The resized solid failed typed readback")
    return data, after, changes


HISTORY, PARTITION, KEYWORDS, DISPLAY = ps.HISTORY, ps.PARTITION, ps.KEYWORDS, ps.DISPLAY
ANGLE = radians(17.)        # where SOLIDWORKS puts a circle's stored point after a diameter edit
PREFIX = "<MOD-DIAM>"


@dataclass(frozen=True)
class Edit:
    sketch: str
    dimension: str      # full name, D1@Sketch2
    old: float          # diameter, metres
    centre: tuple       # sketch (u, v), metres
    point: tuple        # the circle's stored point (u, v), metres
    rotation: tuple     # sketch to model, row-major
    origin: tuple       # metres
    feature: object     # native_extrude_depth.Feature
    record: tuple       # (start, end) of the sketch's record in the history
    exact: bool = True  # the diameter is stored (older files keep only its text; copies then match to 1e-12)


def _model(edit, v):
    r = edit.rotation
    return [sum(r[3 * i + j] * v[j] for j in range(3)) for i in range(3)]


def stored_point(edit, new):
    """The circle's stored point after the edit, and the radius the solid gets: SOLIDWORKS's Parasolid circle has
    the distance from the centre to that point (0.0029999999999999996 for D6 at (14, 9)), not the typed half."""
    cu, cv = edit.centre
    r1 = new / 2.
    u, v = cu + r1 * cos(ANGLE), cv + r1 * sin(ANGLE)
    return (u, v), hypot(u - cu, v - cv)


def model_point(edit, u, v):
    return [o + c for o, c in zip(edit.origin, _model(edit, [u, v, 0.]))]


def find_edit(history, version, tree, sketch, dimension):
    from .native_plane_offset import _owners, _record
    from .native_sketch_dim import _row
    row = _row(tree, sketch)
    require(row.get("type") == "ProfileFeature", "%s is not a sketch" % sketch)
    body = row.get("sketch") or {}
    dims = [d for d in row.get("dimensions") or [] if d.get("name") in (dimension, "%s@%s" % (dimension, sketch))]
    require(len(dims) == 1, "%s has no dimension %s" % (sketch, dimension))
    text = str(dims[0].get("text") or "")
    require(text.startswith(PREFIX), "%s is not a diameter" % dimension)
    old = dims[0].get("system_value")
    if old is None:     # older files keep only the text, rounded for display: the circle gives the exact size
        number = text[len(PREFIX):]
        try:
            shown_mm = float(number)
        except ValueError:
            raise Refused("%s has no value the reader can read" % dimension) from None
        step = 10 ** -(len(number.partition(".")[2]) or 0)
        fits = lambda g: abs(2 * g["radius"] - shown_mm) <= step / 2 + 1e-9     # noqa: E731
    else:
        require(isfinite(old) and old > 1e-6, "Unexpected value of %s" % dimension)
        fits = lambda g: abs(2 * g["radius"] / 1000. - old) <= 1e-9     # noqa: E731
    circles = [g for g in body.get("segments") or [] if g.get("kind") == "arc" and g.get("full_circle") and
               not g.get("construction") and fits(g)]
    require(len(circles) == 1, "%s could be the diameter of %d circles in %s" % (dimension, len(circles), sketch))
    c = circles[0]
    exact = old is not None
    if old is None:
        old = 2 * c["radius"] / 1000.
    users = [f for f in tree["features"] if sketch in (f.get("parents") or []) and f.get("type") != "RefPlane"]
    require(len(users) == 1 and users[0].get("type") in ("Extrusion", "Cut"),
            "%s is not the profile of exactly one Extruded Boss or Cut" % sketch)
    feature = ed.find_feature(history, version, users[0]["name"])
    frame = body.get("to_model") or {}
    require(frame.get("rotation") and frame.get("origin") and abs(frame.get("scale", 1.) - 1.) <= 1e-12,
            "%s has no plane the reader can place" % sketch)
    start, end, _ = _record(_owners(history), sketch, len(history))
    return Edit(sketch, dims[0]["name"], old, (c["center"][0] / 1000., c["center"][1] / 1000.),
                (c["start"][0] / 1000., c["start"][1] / 1000.), tuple(frame["rotation"]),
                tuple(o / 1000. for o in frame["origin"]), feature, (start, end), exact)


def _exact(history, start, end, near):
    """The stored doubles (offset, value) in the record that are within 1e-12 of `near` (the reader's mm / 1000)."""
    return [(at, x) for at in range(start, end - 7) for x in unpack_from("<d", history, at)
            if abs(x - near) <= 1e-12]


def write_history(history, edit, new, version=None):
    """(bytes, [offsets changed]) with the sketch's diameter copies, the circle's stored point and the feature's
    profile points at the new diameter."""
    out = bytearray(history)
    start, end = edit.record
    changed = []
    r1 = new / 2.
    # the stored point: one (u, v) pair equal to the reader's start point
    pairs = [at for at in range(start, end - 15)
             if all(abs(x - p) <= 1e-12 for x, p in zip(unpack_from("<2d", history, at), edit.point))]
    require(len(pairs) == 1, "The circle's stored point is not in %s's record once" % edit.sketch)
    cu, cv = edit.centre
    pack_into("<2d", out, pairs[0], *stored_point(edit, new)[0])
    changed += [pairs[0], pairs[0] + 8]
    copies = [at for at in range(start, end - 7)
              if at not in (pairs[0], pairs[0] + 8) and
              (unpack_from("<d", history, at)[0] == edit.old if edit.exact
               else abs(unpack_from("<d", history, at)[0] - edit.old) <= 1e-12)]
    require(copies, "The diameter has no stored copy in %s's record" % edit.sketch)
    for at in copies:
        pack_into("<d", out, at, new)
        changed.append(at)
    # feature: the circle's u-most point along the model axis of sketch u
    u_axis = _model(edit, [1., 0., 0.])
    k = max(range(3), key=lambda i: abs(u_axis[i]))
    require(abs(abs(u_axis[k]) - 1.) <= 1e-12, "The sketch's u axis is not a model axis")
    old_far = model_point(edit, cu + edit.old / 2., cv)[k]
    new_far = model_point(edit, cu + r1, cv)[k]     # centre + new radius, as SOLIDWORKS adds it
    q = edit.feature.d1
    shift = (lambda o: ed._shift(o, version)) if version is not None else (lambda o: o)
    slot, factor = {0: (0, -1.), 1: (2, -1.), 2: (1, 1.)}[k]
    found = 0
    for at, f in [(q + shift(31) + 8 * k, 1.), (q + shift(55) + 8 * k, 1.), (q + shift(228) + 8 * slot, factor)]:
        if abs(unpack_from("<d", history, at)[0] - f * old_far) <= 1e-12:
            pack_into("<d", out, at, f * new_far)
            changed.append(at)
            found += 1
    require(found, "%s's record does not hold the circle's profile point" % edit.feature.name)
    return bytes(out), sorted(changed)


def shown(value, text):
    """'<MOD-DIAM>14': millimetres, no more decimals than the old text or two, trailing zeros dropped."""
    number = text[len(PREFIX):] if text.startswith(PREFIX) else text
    places = max(len(number.partition(".")[2]), 2)
    d = Decimal(repr(value * 1000.)).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP).normalize()
    return PREFIX + format(d, "f")


def write_keywords(keywords, edit, value):
    name = edit.sketch.encode()
    head = re.search(rb'<Sketch id="\d+" Name="' + re.escape(name) + rb'"[^>]*>', keywords)
    if head is None:
        return keywords
    close = keywords.find(b"</Sketch>", head.end())
    short = edit.dimension.split("@")[0].encode()
    found = list(re.finditer(rb'<Dimension Name="' + re.escape(short) + rb'">([^<]*)</Dimension>',
                             keywords[head.end():close]))
    if len(found) != 1:
        return keywords
    a, b = (head.end() + x for x in found[0].span(1))
    old = keywords[a:b].decode().replace("&lt;", "<").replace("&gt;", ">")
    text = shown(value, old).replace("<", "&lt;").replace(">", "&gt;")
    return keywords[:a] + text.encode() + keywords[b:]


def reads_back(old, new, edit, value):
    """None when the tree reader reads the written file as the source with only the circle and its diameter
    changed. Otherwise the reason."""
    if not new or not new.get("features"):
        return "The written history does not read back"
    if (new.get("errors") or []) != (old.get("errors") or []):
        return "The written history reads with other notes"
    a, b = old["features"], new["features"]
    if [f.get("name") for f in a] != [f.get("name") for f in b]:
        return "The written history lists other features"
    for f, g in zip(a, b):
        if f.get("name") != edit.sketch:
            if f != g:
                return "%s changed in the history" % f.get("name")
            continue
        for d, e in zip(f.get("dimensions") or [], g.get("dimensions") or []):
            if d.get("name") == edit.dimension:
                if d.get("system_value") is not None:
                    if abs((e.get("system_value") or 0.) - value) > 1e-12:
                        return "The written diameter does not read back"
                elif e.get("text") != shown(value, d.get("text") or ""):
                    return "The written diameter's text does not read back"
            elif d != e:
                return "%s changed in the history" % d.get("name")
        s, t = (f.get("sketch") or {}).get("segments") or [], (g.get("sketch") or {}).get("segments") or []
        if len(s) != len(t):
            return "The sketch reads back with other geometry"
        for p, q in zip(s, t):
            if p.get("kind") == "arc" and p.get("full_circle") and abs(2 * p["radius"] / 1000. - edit.old) <= 1e-9:
                if (abs(q.get("radius", 0.) - value * 500.) > 1e-6 or
                        any(abs(x - y) > 1e-6 for x, y in zip(p["center"], q.get("center") or ()))):
                    return "The circle does not read back at its new size"
            elif p != q:
                return "Other sketch geometry changed"
    return None


def rewrite(data, sketch, dimension, new, *, accept=None, codecs=None):
    """The source part with diameter `dimension` of `sketch` at `new` metres. Returns (bytes, details)."""
    from .sw2fc import xt
    from .part_save_version import format_from_streams
    from .native_history_levels import _tree
    if codecs is None:
        from .native_body_position import codecs as load
        codecs = load()
    archive_codec, graph_codec = codecs
    archive = archive_codec["parse_archive"](data)
    streams = {key: member.expanded for key, member in archive.streams.items()}
    require(sum(key.endswith("-ResolvedFeatures") for key in streams) == 1 and PARTITION in streams,
            "Expected one configuration")
    version = format_from_streams(streams)
    tree = _tree(data)
    edit = find_edit(streams[HISTORY], version, tree, sketch, dimension)
    require(isfinite(new) and 1e-6 <= new <= 10. and abs(new - edit.old) > 1e-12, "Unsupported new diameter")
    active, tail = ps.split_partition(streams[PARTITION])
    if tail:
        _, rest = ps.split_partition(tail)
        require(not rest, "Unexpected extra solid frames")
    centre = model_point(edit, edit.centre[0], edit.centre[1])
    axis = _model(edit, [0., 0., 1.])
    raw, solid, changes = resized(active, edit.feature.object_id, centre, axis, edit.old / 2., stored_point(edit, new)[1],
                                  graph_codec, xt)
    if accept is not None:
        require(accept(solid), "The new diameter does not match the shape FreeCAD rebuilt")
    old_box = ps.model_box(streams)
    before = re_.Local(graph_codec["decode"](xt, active))
    box = re_.bounds(old_box, before, solid, changes)
    replacements = ps.write_bounds(streams, old_box, box) if box != tuple(old_box) else {}
    replacements[PARTITION] = ps.frame(raw)
    history, changed = write_history(streams[HISTORY], edit, new, version)
    replacements[HISTORY] = history
    if KEYWORDS in streams:
        replacements[KEYWORDS] = write_keywords(streams[KEYWORDS], edit, new)
    built = archive_codec["rewrite_archive"](archive, replacements, relocate=True)
    if DISPLAY in archive.streams:
        from .native_archive_cache import omit_display
        built = omit_display(archive_codec, archive_codec["parse_archive"](built))
    problem = reads_back(tree, _tree(built), edit, new)
    require(problem is None, problem or "")
    return built, {"sketch": edit.sketch, "dimension": edit.dimension, "feature": edit.feature.name,
                   "old": edit.old, "new": new, "copies": len(changed), "changed": len(changes),
                   "version": version}
