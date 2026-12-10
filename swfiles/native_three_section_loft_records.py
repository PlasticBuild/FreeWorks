# SPDX-License-Identifier: LGPL-2.1-or-later
"""Write the three circle radii and two datums of a measured native Loft."""

from math import hypot, isclose
import re
from struct import pack, pack_into, unpack_from

from . import native_loft_bounds as bounds, native_loft_records as base
from .native_archive_cache import omit_display
from .native_counterbore_pmi import PMI, caption_offset
from .native_off_axis_loft_height import _partition
from .part_save_version import format_from_streams
from .sldtree.archive import read_names, read_scalars
from .sldtree.loft_profiles import _profiles


_TOP_LABEL = re.compile(rb'(<Feature id="[0-9]+" Name="Plane2" Type="Plane"><Dimension Name="D1">)'
                        rb'([0-9]+(?:\.[0-9]+)?)(</Dimension></Feature>)')
# Shifts of D1, the three profile picks and datum display sizes, then the
# distance of the tight envelope from the end of the model header.
_RELEASE_LAYOUT = {15000: (12, 24, 8, 124), 16000: (8, 12, 4, 156), 17000: (0, 0, 0, 160)}
_DATUM_DISPLAY = {"Plane1": 645, "Plane2": 623}


def _history(data, old, new, envelope, release):
    scalar_shift, pick_shift, display_shift, _ = _RELEASE_LAYOUT[release]
    names = read_names(data)
    owners = {row.value: row for row in names if row.object_id is not None}
    profiles = [owners[f"Sketch{i}"] for i in range(1, 4)]
    planes = [owners[f"Plane{i}"] for i in range(1, 3)]
    feature = owners["Loft1"]
    start = feature.offset - len(base._BLEND)
    base.require(data.startswith(base._BLEND, start)
                 and _profiles(data, start, len(data), release=release) == tuple(sketch.object_id for sketch in profiles),
                 "The three-profile Loft selection records changed")
    edited = bytearray(data)
    scalars = read_scalars(data, names, sw_version=release)
    datum_layouts = ((planes[0], profiles[1], planes[1].offset - 84, 355, 404, (1570, 1593)),
                     (planes[1], profiles[2], start - 82, 333, 382, (1468,)))
    for level, (plane, sketch, support, frame, inverse, drivers) in enumerate(datum_layouts, 1):
        before, after = old[level][2], new[level][2]
        if before == after:
            continue
        drive, = [value for value in scalars
                  if plane.offset < value.offset < sketch.offset and value.object_id == plane.object_id - 1]
        base.require(drive.offset - plane.offset + scalar_shift in drivers and base.near(drive.value, before)
                     and data[support:support+8] == pack("<II", 17000 if release == 17000 else 0, plane.object_id),
                     "Could not bind the Loft datum and its sketch support")
        for at in (plane.offset+293, plane.offset+frame,
                   *(drive.offset+off for off in (0, 47, 236, 397, 421, 559, 583))):
            bounds._patch(edited, at, (before,), (after,))
        for at in (plane.offset+inverse, support+35):
            bounds._patch(edited, at, (-before,), (-after,))
    for level, sketch in enumerate(profiles):
        before, after = old[level], new[level]
        representative = feature.offset + 943 - pick_shift + 24 * level
        bounds._patch(edited, representative+16, (before[2],), (after[2],))
        if before[3] == after[3]:
            continue
        arc = sketch.offset + base.SKETCH_PROFILE_POINT
        for at in (arc, representative):
            x, y = unpack_from("<2d", data, at)
            base.require(x >= 0. and y > 0. and base.near(hypot(x, y), before[3]),
                         "A Loft pick no longer lies on its original circle")
            pack_into("<2d", edited, at, x * after[3] / before[3], y * after[3] / before[3])
    if envelope:
        _history_boxes(edited, owners, *envelope, scalar_shift=scalar_shift, display_shift=display_shift)
    return bytes(edited)


def _ghost(payload, old, new):
    length, = unpack_from("<I", payload, 20)
    raw, end = base._unframe(payload, 0, "partition", length)
    decode = base.reader()["decode"]
    before = decode(base.xt, raw)
    transmit = base.xt.parse(raw, binary=True)
    graph = decode(base.xt, raw)
    base.require(graph.encode(base.xt) == raw, "The original three-profile graph cannot be encoded exactly")
    base.require(end == len(payload) and transmit.counts().get("CIRCLE") == transmit.counts().get("PLANE") == 3,
                 "Unexpected three-profile sketch partition")
    changed = set()
    for earlier, later in zip(old, new, strict=True):
        for name, field in (("CIRCLE", "centre"), ("PLANE", "pvec")):
            node, = (node for node in transmit.nodes.values() if node.name == name and
                     node[field][:2] == [0., 0.] and base.near(node[field][2], earlier[2]))
            if name == "CIRCLE":
                base.require(base.near(node["radius"], earlier[3]), "A native Loft ghost circle disagrees with its sketch")
                if earlier[3] != later[3]:
                    graph.set_value(graph.nodes[node.index], "radius", later[3])
                    changed.add((node.index, "radius"))
            if earlier[2] != later[2]:
                graph.set_value(graph.nodes[node.index], field, [0., 0., later[2]])
                changed.add((node.index, field))
    data = graph.encode(base.xt)
    base.require(base.graph_diff(before, decode(base.xt, data)).keys() == changed,
                 "The three-profile Loft changed a field outside the bound geometry")
    return base._frame(data)


def _half(box, axis):
    return (box[axis+3] - box[axis+6]) / 2.


def _projected_fields(front, xz, yz, *, display_shift):
    return {
        "Front Plane": {287: front[6], 295: front[4], 434: _half(front, 0), 442: -_half(front, 0),
                        450: _half(front, 1), 458: -_half(front, 1), 481: front[0], 489: front[1]},
        "Top Plane": {283: xz[6], 299: xz[8], 477: _half(xz, 0), 485: -_half(xz, 0),
                      493: _half(xz, 2), 501: -_half(xz, 2), 524: xz[0], 540: xz[2]},
        "Right Plane": {295: yz[4], 303: yz[5], 481: _half(yz, 2), 489: -_half(yz, 2),
                        497: _half(yz, 1), 505: -_half(yz, 1), 536: yz[1], 544: yz[2]},
        "Plane1": _plane_fields(front, 421, _DATUM_DISPLAY["Plane1"]-display_shift),
        "Plane2": _plane_fields(front, 399, _DATUM_DISPLAY["Plane2"]-display_shift),
    }


def _plane_fields(front, first, span):
    return {277: front[6], 285: front[4], first: front[3], first+8: front[6],
            first+16: front[4], first+24: front[7], span: _half(front, 0), span+8: -_half(front, 0),
            span+16: _half(front, 1), span+24: -_half(front, 1)}


def _history_boxes(edited, owners, before, after, *, scalar_shift, display_shift):
    prior = _projected_fields(*before, display_shift=display_shift)
    updated = _projected_fields(*after, display_shift=display_shift)
    for name, fields in prior.items():
        start = owners[name].offset
        display_start = None
        if name in _DATUM_DISPLAY:
            display_start = _DATUM_DISPLAY[name] - display_shift
            x, reverse_x, y, reverse_y = unpack_from("<4d", edited, start + display_start)
            base.require(x > 0. and y > 0. and base.near(x, -reverse_x) and base.near(y, -reverse_y),
                         "The native Loft datum display spans are invalid")
        for offset, value in fields.items():
            new_value = updated[name][offset]
            if value == new_value:
                continue
            at = start + offset
            if display_start is not None and offset >= display_start:
                # Native resaves can leave these symmetric spans up to
                # 0.036% smaller than the final lightweight projection.
                stored, = unpack_from("<d", edited, at)
                base.require(isclose(stored, value, rel_tol=5e-4, abs_tol=1e-10),
                             "The stored Loft datum display size disagrees with its projection")
                pack_into("<d", edited, at, new_value)
            else:
                bounds._patch(edited, at, (value,), (new_value,))
    y, new_y = before[0][1], after[0][1]
    if y != new_y:
        for off, sign in ((1507, 1), (1531, 1), (1712, -1)):
            bounds._patch(edited, owners["Plane2"].offset+off-scalar_shift, (sign*y,), (sign*new_y,))


def _wall_limits(wall, new, slack):
    # The polynomial spline lies in its control hull. The end faces also
    # carry analytic circular rims; include their full radii.
    vertices = tuple(point for row in wall for point in row)
    height = new[2][2]
    low_z = min(point[2] for point in vertices)
    high_z = max(point[2] for point in vertices)
    base.require((low_z >= 0. or base.near(low_z, 0.))
                 and (high_z <= height or base.near(high_z, height)),
                 "The Loft wall extends beyond its axial bounds")
    cap = max(new[0][3], new[2][3]) + slack * .6
    padding = slack / 5.
    return tuple((min(-cap, min(point[axis] for point in vertices) - padding),
                  max(cap, max(point[axis] for point in vertices) + padding))
                 for axis in range(2))


def _envelope(streams, light, old, new, header_distance, wall=None):
    locations = (4, 341, 735, 1133, 1521, 1903)
    prior = [unpack_from("<10d", light, at) for at in locations]
    before = prior[0]
    scale = new[0][3] / old[0][3]
    former, height = old[2][2], new[2][2]
    base.require(base.near(before[2], former/2.) and before[8]<0.
                 and base.near(before[5]-former, -before[8]), "Unverified three-profile body bounds")
    slack = -before[8] * scale
    half_height = height*.55 + slack*1.1
    limits = _wall_limits(wall, new, slack) if wall is not None else None
    result = []
    for index, at in enumerate(locations):
        box = list(prior[index])
        if limits is None:
            for coord in (0, 1, 3, 4, 6, 7):
                box[coord] *= scale
        else:
            for axis, (low, high) in enumerate(limits):
                if (index, axis) in ((2, 1), (3, 0)):
                    continue
                center = (high + low) / 2.
                box[axis] = center
                if index:
                    low, high = (center + (end - center) * 1.1 for end in (low, high))
                box[axis + 3], box[axis + 6] = high, low
        if index == 0:
            box[2], box[5], box[8] = height / 2., height + slack, -slack
        elif index in (2, 3):
            box[2], box[5], box[8] = height / 2., height / 2. + half_height, height / 2. - half_height
        elif index in (4, 5):
            box[2] = box[5] = box[8] = new[index-3][2]
        box[9] = hypot(*(_half(box, axis) for axis in range(3)))
        pack_into("<10d", light, at, *box)
        result.append(box)
    for at, index, axes in ((545, 1, (0, 1)), (939, 2, (0, 2)), (1337, 3, (2, 1))):
        first, second = axes
        def edges(box):
            return (_half(box, first), -_half(box, first), _half(box, second), -_half(box, second))
        bounds._patch(light, at, edges(prior[index]), edges(result[index]))
    for at, index in ((1725, 4), (2107, 5)):
        limits = (3, 6, 4, 7)
        bounds._patch(light, at, tuple(prior[index][i] for i in limits), tuple(result[index][i] for i in limits))
    config = bytearray(streams[bounds.CONFIG])
    header = bytearray(streams[bounds.HEADER])
    loc = unpack_from("<I", config, 14)[0] + 18 - 464
    saved = pack("<10d", *before)
    header_box = slice(-header_distance, 80-header_distance)
    base.require(loc>=18 and config[loc:loc+80]==saved and header[header_box]==saved
                 and header==streams["Header2"], "The original three-profile model bounds do not agree")
    config[loc:loc+80] = header[header_box] = light[4:84]
    return {bounds.CONFIG: bytes(config), bounds.HEADER: bytes(header), "Header2": bytes(header)}, (
        prior[1:4], result[1:4])


def geometry_replacements(streams, old, new, surfaces):
    """Keep the source spline and section topology when the target release changes."""
    return {base.PARTITION: _partition(streams[base.PARTITION], (old[0], old[2]), (new[0], new[2]),
                                       surface_poles=surfaces),
            base.GHOST: _ghost(streams[base.GHOST], old, new)}


def pmi_replacement(streams, old, new):
    if PMI not in streams:
        return {}
    pmi = bytearray(streams[PMI])
    for index in (1, 2):
        before, after = old[index][2], new[index][2]
        caption = f"D1@Plane{index}".encode("ascii")
        if before != after and caption in pmi:
            at = caption_offset(pmi, caption, b"<DIM>", dimension_type=1)
            base.require(base.near(unpack_from(">d", pmi, at)[0], before), "The Loft PMI disagrees with its datum")
            pack_into(">d", pmi, at, after)
    return {PMI: bytes(pmi)}


def replacements(streams, old, new, surfaces, *, release=17000, wall_bounds=False):
    """Update the native feature, geometry and display records together."""
    changes = geometry_replacements(streams, old, new, surfaces)
    light = bytearray(streams[bounds.LIGHT])
    base.require(len(light)==2201, "Unsupported three-profile lightweight records")
    labels = streams[bounds.KEYWORDS]
    envelope = None
    if wall_bounds or old[0][3] != new[0][3] or old[2][2] != new[2][2]:
        wall = surfaces[1] if wall_bounds else None
        cache_updates, envelope = _envelope(streams, light, old, new, _RELEASE_LAYOUT[release][-1], wall)
        changes.update(cache_updates)
    for level, layout in enumerate(((1489, 1697, bounds.DATUM_LABEL), (1871, 2079, _TOP_LABEL)), 1):
        start, inverse, label = layout
        before, after = old[level][2], new[level][2]
        if before == after:
            continue
        # The bounding records at +48, +72 and +96 are already set when
        # the outer envelope changes.
        sites = (start,) if envelope else (start, start+48, start+72, start+96)
        for at in sites:
            bounds._patch(light, at, (before,), (after,))
        bounds._patch(light, inverse, (-before,), (-after,))
        labels = bounds._dimension_label(labels, before, after, label)
    changes.update({base.HISTORY: _history(streams[base.HISTORY], old, new, envelope, release),
                    bounds.LIGHT: bytes(light), bounds.KEYWORDS: labels})
    changes.update(pmi_replacement(streams, old, new))
    return changes


def rewrite(payload, old, new, surfaces, *, wall_bounds=False):
    codec, _ = base.codecs()
    archive = codec["parse_archive"](payload)
    streams = {name: member.expanded for name, member in archive.streams.items()}
    release = format_from_streams(streams)
    base.require(release in _RELEASE_LAYOUT
                 and [name for name in streams if name.startswith("_MO_VERSION_") and name.endswith("/History")]
                 == [f"_MO_VERSION_{release}/History"],
                 "Expected a measured three-profile Loft release")
    base.require(release == 17000 or not wall_bounds,
                 "Lofts that need wall-based bounds currently require the 2024 file format")
    changes = replacements(streams, old, new, surfaces, release=release, wall_bounds=wall_bounds)
    updated = codec["rewrite_archive"](archive, changes, relocate=True)
    return omit_display(codec, codec["parse_archive"](updated))
