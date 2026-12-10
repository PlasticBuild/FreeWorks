# SPDX-License-Identifier: LGPL-2.1-or-later
"""Rewrite the measured two-circle SOLIDWORKS loft."""

from dataclasses import dataclass
from math import hypot, isclose, isfinite, tau
from struct import pack_into, unpack_from

from . import native_loft_bounds
from .native_archive_cache import omit_display
from .native_partial_revolve_geometry import _frame, _unframe
from .native_patterned_cut_radius_geometry import graph_diff, reader, xt
from .native_shell_records import codecs, require
from .part_save_version import format_from_streams
from .sldtree.archive import read_names, read_scalars
from .sldtree.loft_profiles import LOFT_RELEASES, _BLEND, _profiles, radius_driver


HISTORY = "Contents/Config-0-ResolvedFeatures"
PARTITION = "Contents/Config-0-Partition"
GHOST = "Contents/Config-0-GhostPartition"
SKETCH_PROFILE_POINT = 401
LOFT_PROFILE_POINTS = 0x2f8
TOLERANCE = 1e-12


@dataclass(frozen=True)
class LoftSize:
    lower: float
    upper: float
    height: float

    def as_tuple(self):
        return self.lower, self.upper, self.height


def near(left, right):
    return isclose(left, right, rel_tol=0., abs_tol=TOLERANCE)


def same_size(left, right):
    return all(near(a, b) for a, b in zip(left.as_tuple(), right.as_tuple(), strict=True))


def _rim_level(z, size):
    require(near(z, 0.) or near(z, size.height), "Expected a trim on one of the original Loft caps")
    return 1 if near(z, size.height) else 0


def _replace_graph(raw, old, new, *, ghost=False, bore=None, fillet=None):
    decode = reader()["decode"]
    before = decode(xt, raw)
    transmit = xt.parse(raw, binary=True)
    graph = decode(xt, raw)
    require(graph.encode(xt) == raw, "The original Loft transmit cannot be encoded exactly")
    expected = {"CIRCLE": 2, "PLANE": 2, "FACE": 2, "CONE": 0, "TRIMMED_CURVE": 0, "SP_CURVE": 0} if ghost else {
        "CIRCLE": 4, "PLANE": 2, "FACE": 3, "CONE": 1, "TRIMMED_CURVE": 6, "SP_CURVE": 4}
    if bore is not None:
        require(not ghost, "Unexpected bore in the Loft sketch partition")
        expected.update(CIRCLE=6, FACE=4, CYLINDER=1, BODY=1)
    if fillet is not None:
        require(bore is not None, "The native bore fillet has no circular Cut")
        expected.update(CIRCLE=7, FACE=5, TORUS=1)
    counts = transmit.counts()
    edges = 5 if fillet is not None else 4 if bore is not None else 2
    require(all(counts.get(kind, 0) == count for kind, count in expected.items())
            and counts.get("EDGE") == edges,
            "Unexpected Loft transmit topology")
    changed = set()

    def edit(identity, field, data):
        target = graph.nodes[identity]
        if graph.value(target, field) != data:
            graph.set_value(target, field, data)
            changed.add((identity, field))

    bore_circles = set()
    if bore is not None:
        from .native_bored_loft_records import rewrite_bore

        bore_circles = rewrite_bore(transmit, edit, old, new, *bore, fillet=fillet)
    old_radii = (old.lower, old.upper)
    new_radii = (new.lower, new.upper)
    new_heights = (0., new.height)
    rings = [0, 0]
    planes = {}
    for original in transmit.nodes.values():
        if original.name not in ("CIRCLE", "PLANE"):
            continue
        if original.index in bore_circles:
            continue
        field = "centre" if original.name == "CIRCLE" else "pvec"
        x, y, z = original[field]
        require(x == y == 0., "Expected coaxial circular planes and rims")
        level = _rim_level(z, old)
        edit(original.index, field, [0., 0., new_heights[level]])
        if original.name == "CIRCLE":
            require(near(original["radius"], old_radii[level]), "The original Loft circle radius disagrees")
            edit(original.index, "radius", new_radii[level])
            rings[level] += 1
        else:
            planes[original.index] = level
    require(rings == ([1, 1] if ghost else [2, 2]) and set(planes.values()) == {0, 1},
            "The Loft caps lost their source circles")

    if not ghost:
        cone, = (model for model in transmit.nodes.values() if model.name == "CONE")
        wall = transmit[cone["owner"]]
        center_x, center_y, elevation = cone["pvec"]
        require(wall is not None and wall.name == "FACE" and wall["surface"] == cone.index
                and cone["axis"] == [0., 0., -1.] and center_x == center_y == 0. and near(elevation, old.height)
                and near(cone["radius"], old.upper), "Expected the original analytic Loft cone")
        length = hypot(old.lower-old.upper, old.height)
        require(near(cone["sin_half_angle"], (old.lower-old.upper)/length)
                and near(cone["cos_half_angle"], old.height/length),
                "The native cone angle disagrees with its source circles")
        length = hypot(new.lower-new.upper, new.height)
        cone_fields = (("pvec", [0., 0., new.height]), ("radius", new.upper),
                       ("sin_half_angle", (new.lower-new.upper)/length), ("cos_half_angle", new.height/length))
        for field, value in cone_fields:
            edit(cone.index, field, value)

        uses = {}
        for trim in (item for item in transmit.nodes.values() if item.name == "TRIMMED_CURVE"):
            level = _rim_level(trim["point_1"][2], old)
            ratio = new_radii[level] / old_radii[level]
            for field in ("point_1", "point_2"):
                x, y, z = trim[field]
                require(_rim_level(z, old) == level and near(hypot(x, y), old_radii[level]),
                        "A trim has moved off its original circular rim")
                edit(trim.index, field, [x*ratio, y*ratio, new_heights[level]])
            curve = transmit[trim["basis_curve"]]
            require(curve is not None and curve.name in ("CIRCLE", "SP_CURVE"), "Unexpected Loft trim basis")
            if curve.name == "SP_CURVE":
                require(curve.index not in uses, "Ambiguous Loft surface trim")
                uses[curve.index] = level
        require(len(uses) == 4, "The Loft surface curves are not uniquely bound to both caps")

        for index, level in uses.items():
            surface = transmit[index]
            curve = transmit[surface["b_curve"]]
            nurbs = transmit[curve["nurbs"]]
            vertices = transmit[nurbs["bspline_vertices"]]
            require(vertices.name == "BSPLINE_VERTICES" and nurbs["vertex_dim"] == 2 and not nurbs["rational"],
                    "Unexpected Loft parameter curve")
            points = vertices["vertices"]
            if surface["surface"] == cone.index:
                v = 0. if level else old.height
                require(nurbs["degree"] == 1 and len(points) == 4
                        and near(abs(points[0]-points[2]), tau) and near(points[1], v) and near(points[3], v),
                        "Unexpected parameter span on the Loft cone")
                updated = [points[0], 0. if level else new.height, points[2], 0. if level else new.height]
            else:
                require(planes.get(surface["surface"]) == level and nurbs["periodic"] and nurbs["closed"]
                        and len(points) >= 8 and len(points) % 2 == 0
                        and all(isfinite(p) and abs(p) <= 1.02*old_radii[level] for p in points)
                        and near(points[0], old_radii[level]) and near(points[1], 0.), "Unexpected planar Loft trim")
                ratio = new_radii[level] / old_radii[level]
                updated = [coordinate * ratio for coordinate in points]
            edit(vertices.index, "vertices", updated)

    output = graph.encode(xt)
    require(graph_diff(before, decode(xt, output)).keys() == changed, "The Loft encode changed an unowned record")
    return output


def _write_partition(payload, old, new, *, ghost=False):
    expected, = unpack_from("<I", payload, 20)
    require(expected in (2146, 2484, 2820) if ghost else 16000 <= expected <= 17000, "Unmeasured Loft partition")
    raw, end = _unframe(payload, 0, "partition", expected)
    if ghost:
        require(end == len(payload), "Unexpected Loft sketch transmit trailer")
    else:
        delta_size, = unpack_from("<I", payload, end+20)
        require(delta_size in (976, 984, 1008), "Unexpected Loft rollback width")
        _, trailer = _unframe(payload, end, "deltas", delta_size)
        require(trailer == len(payload), "Unexpected Loft rollback trailer")
    result = _replace_graph(raw, old, new, ghost=ghost)
    return _frame(result) + payload[end:]


def _write_history(raw, old, new, *, release=17000):
    loft = raw.find(_BLEND)
    require(loft >= 0 and raw.find(_BLEND, loft + len(_BLEND)) < 0, "Expected one native Loft class record")
    names = read_names(raw)
    labels = ("Front Plane", "Top Plane", "Right Plane", "Sketch1", "Plane1", "Sketch2", "Loft1")
    owned = [name for name in names if name.object_id is not None and name.value in labels]
    require(tuple(name.value for name in owned) == labels, "Unable to bind the native Loft history owners")
    owners = {name.value: name for name in owned}
    first, plane, second, loft_owner = owned[-4:]
    require(_profiles(raw, loft, len(raw), release=release) == (first.object_id, second.object_id)
            and loft + len(_BLEND) == loft_owner.offset,
            "The original Loft profile IDs changed")
    scalars = read_scalars(raw, names, sw_version=release)
    edited = bytearray(raw)
    for sketch, limit, previous, updated in ((first, plane.offset, old.lower, new.lower),
                                            (second, loft, old.upper, new.upper)):
        point = sketch.offset + SKETCH_PROFILE_POINT
        x, y = unpack_from("<2d", raw, point)
        require(near(hypot(x, y), previous) and x > 0. and y >= 0.,
                "The native Loft sketch point does not match its radius")
        dimension = radius_driver(raw, sketch, limit, scalars, previous)
        # Native edits can journal older sketch dimensions after the Loft was
        # allocated. Those entries are not driving members of the saved sketch.
        require(dimension or not any(sketch.offset < scalar.offset < limit and
                                     scalar.object_id < loft_owner.object_id for scalar in scalars),
                "Found an unsupported dimension on the native Loft sketch")
        if not near(previous, updated):
            pack_into("<2d", edited, point, x * updated/previous, y * updated/previous)
            for offset in dimension:
                pack_into("<d", edited, offset, updated)
    positions = loft + LOFT_PROFILE_POINTS - {15000: 16, 16000: 8, 17000: 0}[release]
    lx, ly, lz, ux, uy, uz = unpack_from("<6d", raw, positions)
    require(near(lx, 0.) and near(ly, old.lower) and lz == 0.
            and near(ux, 0.) and near(uy, old.upper) and near(uz, old.height),
            "Native Loft profile representatives do not match the two original circles")
    if not near(old.lower, new.lower):
        pack_into("<2d", edited, positions, lx * new.lower/old.lower, new.lower)
    if not near(old.upper, new.upper):
        pack_into("<2d", edited, positions+24, ux * new.upper/old.upper, new.upper)
    if not near(old.height, new.height):
        pack_into("<d", edited, positions+40, new.height)
    if not near(old.lower, new.lower) or not near(old.height, new.height):
        drives = [scalar for scalar in scalars
                  if scalar.object_id == plane.object_id - 1 and plane.offset < scalar.offset < second.offset]
        require(len(drives) == 1 and near(drives[0].value, old.height), "Unable to bind the native Loft offset")
        native_loft_bounds.history_bounds(edited, owners, drives[0].offset, old, new, loft, release=release)
    return bytes(edited)


def check_size(size):
    require(all(isfinite(value) for value in size.as_tuple())
            and 0 < size.upper < size.lower and size.height > 0,
            "Use a positive upper Loft radius smaller than the lower radius and a positive height")


def _inputs(payload, old, new, *, releases=(17000,)):
    check_size(old)
    check_size(new)
    codec, _ = codecs()
    archive = codec["parse_archive"](payload)
    streams = {name: item.expanded for name, item in archive.streams.items()}
    release = format_from_streams(streams)
    require(release in releases
            and [name for name in streams if name.startswith("_MO_VERSION_") and name.endswith("/History")]
            == [f"_MO_VERSION_{release}/History"]
            and [name for name in streams if name.endswith("-ResolvedFeatures")] == [HISTORY],
            "Native Loft export requires a measured single-configuration part release")
    return codec, archive, streams


def _replacements(streams, old, new, *, update_label=True, release=17000):
    edited = {
        HISTORY: _write_history(streams[HISTORY], old, new, release=release),
        PARTITION: _write_partition(streams[PARTITION], old, new),
        GHOST: _write_partition(streams[GHOST], old, new, ghost=True),
    }
    if not near(old.lower, new.lower) or not near(old.height, new.height):
        edited.update(native_loft_bounds.stream_bounds(streams, old, new, release=release))
    if update_label:
        labels = streams[native_loft_bounds.KEYWORDS]
        updated = native_loft_bounds.dimension_labels(labels, old, new)
        if updated != labels:
            edited[native_loft_bounds.KEYWORDS] = updated
    return edited


def qualify(payload, size):
    _, _, streams = _inputs(payload, size, size, releases=LOFT_RELEASES)
    _replacements(streams, size, size, release=format_from_streams(streams))


def rewrite(payload, old, new):
    """Write new dimensions without replacing the original feature owners."""
    codec, archive, streams = _inputs(payload, old, new, releases=LOFT_RELEASES)
    if same_size(old, new):
        return payload
    replacements = _replacements(streams, old, new, release=format_from_streams(streams))
    edited = codec["rewrite_archive"](archive, replacements, relocate=True)
    return omit_display(codec, codec["parse_archive"](edited))

