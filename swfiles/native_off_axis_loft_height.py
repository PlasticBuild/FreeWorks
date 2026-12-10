# SPDX-License-Identifier: LGPL-2.1-or-later
"""Rewrite the measured off-axis SOLIDWORKS circular Loft profiles and datum."""

from math import hypot
from struct import pack_into, unpack_from

from . import native_loft_bounds as bounds, native_loft_records as base
from .native_archive_cache import omit_display
from .sldtree.archive import read_names, read_scalars
from .sldtree.loft_profiles import _profiles, radius_driver


SKETCH_CENTER = 259
RADIAL_DISPLAY_LAYOUTS = {
    732: (930, 1164), 1197: (1036, 1270),
    679: (866, None), 694: (930, None), 1144: (972, None), 1159: (1036, None),
}


def _level(z, profiles):
    base.require(base.near(z, profiles[0][2]) or base.near(z, profiles[1][2]),
                 "Unexpected Loft rim level")
    return int(base.near(z, profiles[1][2]))


def _profile_point(point, old, new):
    cx, cy, _, radius = old
    x, y = point
    if (cx, cy, radius) == (new[0], new[1], new[3]):
        return x, y
    scale = new[3] / radius
    return new[0] + (x - cx) * scale, new[1] + (y - cy) * scale


def _model_point(point, old, new):
    z = point[2]
    level = _level(z, old)
    return [*_profile_point(point[:2], old[level], new[level]), z if old[level][2] == new[level][2] else new[level][2]]


def _partition(payload, old, new, *, ghost=False, surface_poles=None):
    size, = unpack_from("<I", payload, 20)
    raw, end = base._unframe(payload, 0, "partition", size)
    if ghost:
        base.require(size in (2146, 2484) and end == len(payload), "Unexpected off-axis sketch partition")
    else:
        delta_size, = unpack_from("<I", payload, end + 20)
        _, tail = base._unframe(payload, end, "deltas", delta_size)
        base.require(tail == len(payload), "Unexpected off-axis rollback partition")
    decode = base.reader()["decode"]
    graph = decode(base.xt, raw)
    original = decode(base.xt, raw)
    base.require(graph.encode(base.xt) == raw, "Cannot reproduce the off-axis native graph")
    transmit = base.xt.parse(raw, binary=True)
    changed = set()
    scales = tuple(after[3] / before[3] for before, after in zip(old, new, strict=True))

    def replace(node, field, value):
        if node[field] != value:
            graph.set_value(graph.nodes[node.index], field, value)
            changed.add((node.index, field))

    counts = transmit.counts()
    base.require(counts.get("CIRCLE") == counts.get("PLANE") == 2 and
                 (ghost or counts.get("TRIMMED_CURVE") == 6 and counts.get("SP_CURVE") == 4),
                 "Unexpected off-axis profile geometries")
    if ghost and size == 2484:
        anchor, = (node for node in transmit.nodes.values() if node.name == "POINT")
        base.require(anchor["pvec"] == [0., 0., 0.], "Unexpected projected origin in the Loft sketch partition")
    planar_curves = []
    for node in transmit.nodes.values():
        if node.name == "CIRCLE":
            level = _level(node["centre"][2], old)
            base.require(all(base.near(a, b) for a, b in zip(
                (*node["centre"], node["radius"]), old[level], strict=True)),
                "The old native rim disagrees with the sketch")
            replace(node, "centre", _model_point(node["centre"], old, new))
            if not base.near(old[level][3], new[level][3]):
                replace(node, "radius", new[level][3])
        elif node.name == "PLANE":
            replace(node, "pvec", _model_point(node["pvec"], old, new))
        elif node.name == "TRIMMED_CURVE":
            for field in ("point_1", "point_2"):
                replace(node, field, _model_point(node[field], old, new))
        elif node.name == "NURBS_SURF" and surface_poles is not None:
            knot, rows = surface_poles
            vertices = transmit[node["bspline_vertices"]]
            knots = transmit[node["v_knots"]]
            base.require(vertices.name == "BSPLINE_VERTICES" and knots.name == "KNOT_SET"
                         and node["n_v_vertices"] == 5 and len(vertices["vertices"]) == len(rows) * 15,
                         "Unexpected three-profile Loft surface fields")
            replace(vertices, "vertices", [v for row in rows for point in row for v in point])
            replace(knots, "knots", [0., knot, 1.])
        elif node.name == "NURBS_SURF" or (node.name == "NURBS_CURVE" and node["vertex_dim"] == 3):
            vertices = transmit[node["bspline_vertices"]]
            base.require(vertices.name == "BSPLINE_VERTICES", "Missing Loft spline vertices")
            replace(vertices, "vertices", _move_vertices(vertices["vertices"], node, old, new))
        elif node.name == "SP_CURVE":
            carrier = transmit[node["surface"]]
            if carrier.name == "PLANE":
                planar_curves.append((transmit[node["b_curve"]], _level(carrier["pvec"][2], old)))
        elif node.name == "EDGE" and not ghost:
            scale = max(scales)
            if scale > 1. and not base.near(scale, 1.):
                base.require(node["tolerance"] is not None, "Missing native rim tolerance")
                replace(node, "tolerance", node["tolerance"] * scale)

    base.require(len(planar_curves) == (0 if ghost else 2), "Unexpected off-axis planar trims")
    for boundary, level in planar_curves:
        curve = transmit[boundary["nurbs"]]
        vertices = transmit[curve["bspline_vertices"]]
        base.require(boundary.name == "B_CURVE" and curve.name == "NURBS_CURVE"
                     and curve["vertex_dim"] == 2 and not curve["rational"],
                     "Unexpected Loft cap spline basis")
        replace(vertices, "vertices", [term * scales[level] for term in vertices["vertices"]])

    data = graph.encode(base.xt)
    base.require(base.graph_diff(original, decode(base.xt, data)).keys() == changed,
                 "The off-axis Loft changed an unowned field")
    return base._frame(data) + payload[end:]


def _move_vertices(coordinates, spline, old, new):
    width = spline["vertex_dim"]
    base.require((width, bool(spline["rational"])) in ((3, False), (4, True)) and len(coordinates) % width == 0,
                 "Unexpected Loft spline vertex layout")
    points = zip(*(coordinates[i::width] for i in range(width)), strict=True)
    moved = []
    for point in points:
        if width == 3:
            moved.extend(_model_point(point, old, new))
        else:
            weight = point[3]
            base.require(weight > 0., "Invalid rational Loft weight")
            updated = _model_point([coord / weight for coord in point[:3]], old, new)
            moved.extend([*(value * weight for value in updated), weight])
    return moved


def _replace_z_box(data, at, before, after, *, reference=False):
    box = list(unpack_from("<10d", data, at))
    cx, cy, z, xmax, ymax, top, xmin, ymin, bottom, diag = box
    base.require(base.near(z, before/2) and bottom < 0. and top > before
                 and base.near(top-before, -bottom) and xmin <= cx <= xmax and ymin <= cy <= ymax,
                 "Invalid off-axis Loft bounding box")
    hx, hy, hz = (xmax-xmin)/2, (ymax-ymin)/2, (top-bottom)/2
    base.require(base.near(diag, hypot(hx, hy, hz)), "Unexpected off-axis Loft bounding radius")
    half = (after-before)/2
    stretch = half if reference else 1.1*half
    box[2] += half
    box[5] += half+stretch
    box[8] += half-stretch
    box[9] = hypot(hx, hy, hz+stretch)
    pack_into("<10d", data, at, *box)
    return z, top, bottom, box[2], box[5], box[8]


def _circle_extents(profiles, axis):
    return (min(profile[axis] - profile[3] for profile in profiles),
            max(profile[axis] + profile[3] for profile in profiles))


def _replace_xy_box(light, old_box, old, new):
    tight = list(unpack_from("<10d", light, 4))
    scale = max(1., *(b[3] / a[3] for a, b in zip(old, new, strict=True)))
    for axis in (0, 1):
        lower, upper = _circle_extents(old, axis)
        updated_lower, updated_upper = _circle_extents(new, axis)
        low_slack = lower - old_box[axis + 6]
        high_slack = old_box[axis + 3] - upper
        base.require(0 <= low_slack < 2e-5 and 0 <= high_slack < 2e-5,
                     "Unexpected padding around the off-axis Loft rims")
        tight[axis + 6] = updated_lower - low_slack * scale
        tight[axis + 3] = updated_upper + high_slack * scale
        tight[axis] = (tight[axis + 3] + tight[axis + 6]) / 2
    tight[9] = hypot(*((hi - lo) / 2 for hi, lo in zip(tight[3:6], tight[6:9], strict=True)))
    pack_into("<10d", light, 4, *tight)

    front = unpack_from("<10d", light, 341)
    for at, axes in ((341, (0, 1)), (735, (0,)), (1133, (1,)), (1521, (0, 1))):
        box = list(unpack_from("<10d", light, at))
        for axis in axes:
            old_center = old_box[axis]
            old_half = (old_box[axis + 3] - old_box[axis + 6]) * .55
            base.require(all(base.near(value, expected) for value, expected in zip(
                (box[axis], box[axis + 3], box[axis + 6]),
                (old_center, old_center + old_half, old_center - old_half), strict=True)),
                "Unexpected off-axis plane projection")
            box[axis] = tight[axis]
            half = (tight[axis + 3] - tight[axis + 6]) * .55
            box[axis + 3] = box[axis] + half
            box[axis + 6] = box[axis] - half
        box[9] = hypot(*((hi - lo) / 2 for hi, lo in zip(box[3:6], box[6:9], strict=True)))
        pack_into("<10d", light, at, *box)
    updated = unpack_from("<10d", light, 341)
    edges = (3, 6, 4, 7)
    bounds._patch(light, 1725, tuple(front[index] for index in edges),
                  tuple(updated[index] for index in edges))
    return front, updated


def _metadata(streams, old, new):
    before, after = old[1][2], new[1][2]
    light, config, header = (bytearray(streams[key]) for key in (bounds.LIGHT, bounds.CONFIG, bounds.HEADER))
    nominal = unpack_from("<I", config, 14)[0] + 18 - 464
    # The anchored upper profile can add two bytes in the configuration header.
    matches = [at for at in (nominal, nominal - 2) if at > 18 and config[at:at+80] == light[4:84]]
    base.require(len(light) == 1819 and len(matches) == 1 and streams["Header2"] == header
                 and light[4:84] == header[-160:-80],
                 "Off-axis Loft configuration bounds are inconsistent")
    loc, = matches
    original_box = unpack_from("<10d", light, 4)
    _replace_z_box(light, 4, before, after, reference=True)
    xz = _replace_z_box(light, 735, before, after)
    yz = _replace_z_box(light, 1133, before, after)
    base.require(all(base.near(a, b) for a, b in zip(xz, yz, strict=True)),
                 "The two saved Loft elevations disagree")
    for at in (1489, 1537, 1561, 1585):
        bounds._patch(light, at, (before,), (after,))
    bounds._patch(light, 1697, (-before,), (-after,))
    projections = _replace_xy_box(light, original_box, old, new) if any(
        _changed(a, b) for a, b in zip(old, new, strict=True)) else None
    config[loc:loc+80] = header[-160:-80] = light[4:84]
    return {
        bounds.LIGHT: bytes(light), bounds.CONFIG: bytes(config),
        bounds.HEADER: bytes(header), "Header2": bytes(header),
    }, xz, projections


def _history_xy(data, owners, before, after):
    def fields(label, offsets):
        start = owners[label].offset
        for offset, index in offsets:
            bounds._patch(data, start + offset, (before[index],), (after[index],))

    fields("Front Plane", ((287, 6), (295, 4), (481, 0), (489, 1)))
    fields("Top Plane", ((283, 6), (524, 0)))
    fields("Right Plane", ((295, 4), (536, 1)))
    fields("Plane1", ((277, 6), (285, 4), (421, 3), (429, 6), (437, 4), (445, 7)))
    for label, axis, positive, negative in (
        ("Front Plane", 0, 434, 442), ("Front Plane", 1, 450, 458),
        ("Top Plane", 0, 477, 485), ("Right Plane", 1, 497, 505),
        ("Plane1", 0, 645, 653), ("Plane1", 1, 661, 669),
    ):
        start = owners[label].offset
        half = before[axis + 3] - before[axis]
        new_half = after[axis + 3] - after[axis]
        saved, = unpack_from("<d", data, start + positive)
        # A prior interactive edit may have kept the datum's display size.
        if label != "Plane1" or base.near(half, saved):
            bounds._patch(data, start + positive, (half,), (new_half,))
            bounds._patch(data, start + negative, (-half,), (-new_half,))


def _history(data, old, new, elevation, projections):
    before, after = old[1][2], new[1][2]
    loft = data.index(base._BLEND)
    names = read_names(data)
    owners = {owner.value: owner for owner in names if owner.object_id is not None}
    plane = owners["Plane1"]
    upper = owners["Sketch2"]
    lower = owners["Sketch1"]
    loft_owner = owners["Loft1"]
    base.require(_profiles(data, loft, len(data)) == (lower.object_id, upper.object_id)
                 and loft + len(base._BLEND) == loft_owner.offset,
                 "The original off-axis Loft profile IDs changed")
    scalars = read_scalars(data, names, sw_version=17000)
    drive, = [param for param in scalars
              if param.object_id == plane.object_id-1 and plane.offset < param.offset < upper.offset]
    center, top, bottom, new_center, new_top, new_bottom = elevation
    edited = bytearray(data)

    def fields(owner, offsets, old, new):
        for offset in offsets:
            bounds._patch(edited, owner + offset, (old,), (new,))

    fields(plane.offset, (293, 355), before, after)
    fields(plane.offset, (404,), -before, -after)
    fields(drive.offset, (0, 47, 236, 397, 421, 559, 583), before, after)
    fields(loft, (-47,), -before, -after)
    for level, (sketch, limit) in enumerate(((lower, plane.offset), (upper, loft))):
        original, updated = old[level], new[level]
        representative = loft + base.LOFT_PROFILE_POINTS + 24 * level
        pick = unpack_from("<3d", data, representative)
        base.require(base.near(pick[2], original[2]), "Unexpected Loft section level")
        if _changed(original, updated):
            _sketch(edited, sketch, limit, scalars, original, updated, loft_owner.object_id)
            base.require(base.near(hypot(pick[0]-original[0], pick[1]-original[1]), original[3]),
                         "The original Loft pick does not lie on its circle")
            pack_into("<2d", edited, representative, *_profile_point(pick[:2], original, updated))
        fields(representative, (16,), original[2], updated[2])
    top_owner = owners["Top Plane"].offset
    right_owner = owners["Right Plane"].offset
    fields(top_owner, (299,), bottom, new_bottom)
    fields(right_owner, (303,), top, new_top)
    for owner, pos, neg, mid in ((top_owner, 493, 501, 540), (right_owner, 481, 489, 544)):
        fields(owner, (pos,), top-center, new_top-new_center)
        fields(owner, (neg,), bottom-center, new_bottom-new_center)
        fields(owner, (mid,), center, new_center)
    if projections is not None:
        _history_xy(edited, owners, *projections)
    return bytes(edited)


def _changed(old, new):
    return any(not base.near(old[index], new[index]) for index in (0, 1, 3))


def _sketch(data, sketch, limit, scalars, old, new, loft_id):
    x, y, _, radius = old
    cx, cy, _, size = new
    bounds._patch(data, sketch.offset + SKETCH_CENTER, (x, y), (cx, cy))
    point = sketch.offset + base.SKETCH_PROFILE_POINT
    px, py = unpack_from("<2d", data, point)
    base.require(base.near(hypot(px-x, py-y), radius), "The original sketch rim does not match its radius")
    pack_into("<2d", data, point, *_profile_point((px, py), old, new))
    # The dimension binder needs the old values to qualify its driving record.
    dimensions = radius_driver(data, sketch, limit, scalars, radius, (x, y))
    base.require(dimensions or not any(sketch.offset < scalar.offset < limit and scalar.object_id < loft_id
                                      for scalar in scalars), "Unsupported off-axis sketch dimension")
    if dimensions:
        drive = dimensions[0]
        layout = drive - sketch.offset
        # Two identical geometric display witnesses precede the dimension's
        # radius cache. The lower handle also stores the origin displacement.
        base.require(layout in RADIAL_DISPLAY_LAYOUTS, "Unmeasured off-axis radius handle")
        display, handle = RADIAL_DISPLAY_LAYOUTS[layout]
        bounds._patch(data, drive + display, (radius, -1., x, y), (size, -1., cx, cy))
        bounds._patch(data, drive + display + 64, (x, y), (cx, cy))
        if handle is not None:
            offset = drive + handle
            old_value = radius if offset in dimensions else hypot(x, y)
            new_value = hypot(cx, cy) if (cx or cy) else size
            bounds._patch(data, offset, (old_value,), (new_value,))
        for offset in dimensions:
            if handle is None or offset != drive + handle:
                bounds._patch(data, offset, (radius,), (size,))


def replacements(streams, old, new):
    new = tuple(tuple(a if base.near(a, b) else b for a, b in zip(before, after, strict=True))
                for before, after in zip(old, new, strict=True))
    changes, elevation, projections = _metadata(streams, old, new)
    changes[base.HISTORY] = _history(streams[base.HISTORY], old, new, elevation, projections)
    changes[base.PARTITION] = _partition(streams[base.PARTITION], old, new)
    changes[base.GHOST] = _partition(streams[base.GHOST], old, new, ghost=True)
    return changes


def rewrite(payload, old, new):
    codec, _ = base.codecs()
    archive = codec["parse_archive"](payload)
    streams = {name: item.expanded for name, item in archive.streams.items()}
    base.require([name for name in streams if name.endswith("-Partition")] == [base.PARTITION]
                 and "_MO_VERSION_17000/History" in streams, "Expected one off-axis 2024 Loft configuration")
    changes = replacements(streams, old, new)
    sizes = [base.LoftSize(profiles[0][3], profiles[1][3], profiles[1][2]) for profiles in (old, new)]
    changes[bounds.KEYWORDS] = bounds.dimension_labels(streams[bounds.KEYWORDS], *sizes)
    written = codec["rewrite_archive"](archive, changes, relocate=True)
    return omit_display(codec, codec["parse_archive"](written))
