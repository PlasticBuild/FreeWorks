# SPDX-License-Identifier: LGPL-2.1-or-later
"""Write both upstream loft dimensions and the through bore in a native part."""

from math import hypot, isfinite
import re
from struct import pack_into, unpack_from

from . import native_loft_bounds as bounds, native_loft_records as loft
from .native_archive_cache import omit_display
from .sldtree.archive import read_names, read_scalars
from .sldtree.loft_profiles import bore_radius_driver


LABELS = ("Sketch1", "Plane1", "Sketch2", "Loft1", "Sketch3", "Cut-Extrude1")
BORE_LABEL = re.compile(rb'(<Sketch id="[0-9]+" Name="Sketch3" Dissectable="true"><Dimension Name="D1">R)'
                        rb'([0-9]+(?:\.[0-9]+)?)(</Dimension></Sketch>)')


def check_fit(size, bore):
    loft.check_size(size)
    x, y, radius = bore
    loft.require(all(map(isfinite, bore)) and 0 < radius and hypot(x, y) + radius + 1e-7 < size.upper,
                 "Keep the through bore completely inside the smaller Loft circle")


def rewrite_bore(graph, edit, old, new, original, changed, *, fillet=None):
    x, y, radius = original
    cx, cy, target = changed
    cylinder, = (node for node in graph.nodes.values() if node.name == "CYLINDER")
    face = graph[cylinder["owner"]]
    loft.require(face.name == "FACE" and face["surface"] == cylinder.index
                 and all(loft.near(a, b) for a, b in zip(cylinder["axis"], (0., 0., -1.), strict=True))
                 and loft.near(cylinder["radius"], radius)
                 and all(loft.near(a, b) for a, b in zip(cylinder["pvec"], (x, y, old.height + 1e-7), strict=True)),
                 "Unexpected cylindrical Loft bore")
    edit(cylinder.index, "pvec", [cx, cy, new.height + 1e-7])
    edit(cylinder.index, "radius", target)
    from .native_bore_fillet_records import rim_dimensions

    rings = rim_dimensions(graph, edit, old, new, original, changed, fillet)
    circles = {}
    for edge in (node for node in graph.nodes.values() if node.name == "EDGE"):
        curve = graph[edge["curve"]]
        if curve.name != "CIRCLE":
            continue
        faces = edge_surfaces(graph, edge)
        kinds = frozenset(graph[index].name for index in faces)
        matches = [i for i, (owners, z, r, _, _) in enumerate(rings)
                   if kinds == owners and loft.near(curve["centre"][2], z) and loft.near(curve["radius"], r)]
        loft.require(curve["owner"] == edge.index and len(faces) == 2 and len(matches) == 1
                     and all(loft.near(a, b) for a, b in zip(curve["centre"][:2], (x, y), strict=True)),
                     "The native cut rim does not agree with its sketch")
        level, = matches
        loft.require(level not in circles, "Duplicate native bore rim")
        _, _, _, z, r = rings[level]
        edit(curve.index, "centre", [cx, cy, z])
        edit(curve.index, "radius", r)
        circles[level] = curve.index
    loft.require(len(circles) == len(rings), "The native Cut's circular rims are incomplete")
    return set(circles.values())


def edge_surfaces(graph, edge):
    fin = graph[edge["fin"]]
    return {graph[graph[item["loop"]]["face"]]["surface"] for item in (fin, graph[fin["other"]])}


def _history(source, old, new, bore, target, *, release=17000):
    edited = bytearray(loft._write_history(source, old, new, release=release))
    names = read_names(source)
    owners = [item for item in names if item.object_id is not None and item.value in LABELS]
    loft.require(tuple(owner.value for owner in owners) == LABELS, "The Loft and Cut feature owners have changed")
    sketch, cut = owners[-2:]
    x, y, radius = bore
    cx, cy, updated = target
    center = sketch.offset + 259
    rim = sketch.offset + loft.SKETCH_PROFILE_POINT
    px, py = unpack_from("<2d", source, rim)
    loft.require(loft.near(hypot(px-x, py-y), radius), "The cut sketch point is off its original circle")
    bounds._patch(edited, center, (x, y), (cx, cy))
    bounds._patch(edited, rim, (px, py), (cx+(px-x)*updated/radius, cy+(py-y)*updated/radius))
    scalars = read_scalars(source, names, sw_version=release)
    dim = bore_radius_driver(source, sketch, cut.offset, scalars, radius, release=release)
    active = [row for row in scalars if sketch.offset < row.offset < cut.offset and row.object_id < cut.object_id]
    loft.require(bool(dim) == bool(active), "The driving cut-sketch dimension is unresolved")
    if dim:
        value, display, cache = dim
        bounds._patch(edited, value, (radius,), (updated,))
        bounds._patch(edited, cache, (radius,), (updated,))
        bounds._patch(edited, display, (radius, -1., x, y), (updated, -1., cx, cy))
        bounds._patch(edited, display+64, (x, y), (cx, cy))
    return bytes(edited), bool(dim)


def _rollback(raw, before, after, *, bore=None, upper=True):
    edited = bytearray(raw)
    slope = hypot(before.lower - before.upper, before.height)
    next_slope = hypot(after.lower - after.upper, after.height)
    cap_rims = []
    loose_planes = []
    cone_surfaces = []
    lower_rim = []
    fillet_planes = (bytes.fromhex("00010001"), bytes.fromhex("00100082" if upper else "00100083"))
    cut_plane = bytes.fromhex("00510000000200a3" if len(raw) == 3578 else "001fff0004000000")

    # Native saves can add journal records ahead of these curves and surfaces.
    # Bind their axes, centre, radius and parameter fields instead of absolute positions.
    for at in range(17, len(raw) - 80):
        if raw[at-17] == 43 and raw[at-16:at] == bytes(16) and loft.near(
                unpack_from(">d", raw, at)[0], before.height):
            normal = unpack_from(">3d", raw, at+8)
            data = unpack_from(">4d", raw, at+32)
            if normal in ((0., 0., 1.), (0., 0., -1.)) and data[:3] == (normal[2], 0., 0.):
                if loft.near(data[3], before.upper):
                    cap_rims.append(at)
                elif normal[2] == 1. and (
                        raw[at+56:at+64] == cut_plane
                        or bore is not None and raw[at+56:at+60] in fillet_planes):
                    loose_planes.append(at)
            elif (normal == (0., 0., -1.) and loft.near(data[0], before.upper)
                  and loft.near(data[1], (before.lower - before.upper) / slope)
                  and loft.near(data[2], before.height / slope)
                  and (data[3], *unpack_from(">2d", raw, at+64)) == (-1., 0., 0.)):
                cone_surfaces.append(at)
        if raw[at-4] == 43 and raw[at-1] == 1 and raw[at+16:at+24] == bytes(8):
            lower, y, _, other, other_y = unpack_from(">5d", raw, at)
            if (loft.near(lower, before.lower) and loft.near(other, before.lower)
                    and all(0. < value < before.lower * 1e-14 for value in (y, other_y))):
                lower_rim.append((at, y, other_y))
    extra = int(bore is not None)
    loft.require(len(cap_rims) == 2 + extra and len(lower_rim) == 1 + int(bore is not None and upper)
                 and len(cone_surfaces) <= 1 and len(loose_planes) == (1 if bore else len(cone_surfaces)),
                 "The Loft rollback faces and two active rims could not be bound")
    for at in (*cap_rims, *loose_planes, *cone_surfaces):
        if before.height != after.height:
            pack_into(">d", edited, at, after.height)
    for at in cap_rims:
        if before.upper != after.upper:
            pack_into(">d", edited, at+56, after.upper)
    for at in cone_surfaces:
        if not loft.same_size(before, after):
            pack_into(">3d", edited, at+32, after.upper,
                      (after.lower - after.upper) / next_slope, after.height / next_slope)
    for at, y, other_y in lower_rim:
        if before.lower != after.lower:
            pack_into(">2d", edited, at, after.lower, y * after.lower / before.lower)
            pack_into(">2d", edited, at+24, after.lower, other_y * after.lower / before.lower)
    if bore is not None:
        from .native_bore_fillet_records import rollback_bore

        rollback_bore(raw, edited, before, after, *bore)
    return loft._frame(bytes(edited))


def replacements(streams, old, new, bore, target, *, update_labels=True, release=17000):
    check_fit(old, bore)
    check_fit(new, target)
    partition = streams[loft.PARTITION]
    size, = unpack_from("<I", partition, 20)
    loft.require(16000 <= size <= 64000, "Unmeasured Loft bore partition")
    raw, end = loft._unframe(partition, 0, "partition", size)
    delta_size, = unpack_from("<I", partition, end+20)
    loft.require(3200 <= delta_size <= 16000, "Unmeasured Loft bore rollback frame")
    delta, last = loft._unframe(partition, end, "deltas", delta_size)
    loft.require(last == len(partition), "Unmeasured Loft bore rollback trailer")
    model = loft._replace_graph(raw, old, new, bore=(bore, target))
    history, driven = _history(streams[loft.HISTORY], old, new, bore, target, release=release)
    changes = {
        loft.PARTITION: loft._frame(model) + _rollback(delta, old, new),
        loft.HISTORY: history,
        loft.GHOST: loft._write_partition(streams[loft.GHOST], old, new, ghost=True),
    }
    if not loft.near(old.lower, new.lower) or not loft.near(old.height, new.height):
        changes.update(bounds.stream_bounds(streams, old, new, configuration_widths=(22076, 22264), release=release))
    if update_labels:
        keywords = bounds.dimension_labels(streams[bounds.KEYWORDS], old, new)
        if driven and not loft.near(bore[2], target[2]):
            keywords = bounds._dimension_label(keywords, bore[2], target[2], BORE_LABEL)
        changes[bounds.KEYWORDS] = keywords
    return changes


def rewrite(payload, old, new, bore, target):
    codec, archive, streams = loft._inputs(payload, old, new, releases=loft.LOFT_RELEASES)
    changes = replacements(streams, old, new, bore, target, release=loft.format_from_streams(streams))
    if loft.same_size(old, new) and all(loft.near(a, b) for a, b in zip(bore, target, strict=True)):
        return payload
    encoded = codec["rewrite_archive"](archive, changes, relocate=True)
    return omit_display(codec, codec["parse_archive"](encoded))
