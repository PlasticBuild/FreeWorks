# SPDX-License-Identifier: LGPL-2.1-or-later
"""Preserve the measured native Delete Face history during stock, face and mode edits."""

from collections import Counter
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import json
from math import hypot, isclose, isfinite
from pathlib import Path, PureWindowsPath
import re
from struct import pack, pack_into, unpack_from
from xml.etree.ElementTree import ParseError
from zlib import compress

from .delete_patch import DeletePatch, cylinder_data, feature_mode, matches_result, same_circle, selected_face, stock_cap
from .native_archive_cache import omit_display
from .native_body_mirror import COUNTS, DEPTH_COPIES, VECTORS, body_geometry, pad_depth, write_depth_index
from .native_body_position import CONFIG, HEADER, HISTORY, KEYWORDS, LIGHTWEIGHT, PARTITION, SEED
from .native_body_position import codecs, read_source, write_bounds
from .native_body_rigid import IDENTITY, ZERO, Pose, envelope, read_frame
from .native_body_rotation import rewrite_pad_pmi
from .native_complex_assembly_records import wide
from .native_composed_profile import native_profiles
from .native_counterbore_pmi import PMI, caption_offset
from .native_named_configuration_records import XML_PART, config_records
from .sldtree.archive import read_classes, read_names
from .sldtree.delete_patch_history import CYLINDER, SINGLE, body_roster, radius_slots, read_circles, read_selection, rollback_tip
from .sldtree.delete_patch_history import write_cap, write_circles, write_driving_radii, write_tangent_mode


MARKER = "FreeWorksDeletePatchState"
SOURCE = "FreeWorksDeletePatchSource"
TIMELINE = "FreeWorksDeletePatchTimeline"
_KEEP_POSITION = object()
_UPSTREAM_FOOTPRINT = (.035625, .0235)
_UPSTREAM_BORES = ((.00875, .010625, .00295), (.0225, .0115, .00335))
_UPSTREAM_SEEDS = {
    34: ("pad", .018125, "0dcdd05942981c5eb5aca7d92650eb6cf6d643b470cbf1340f0a88ee693a3213"),
    42: ("cut", .01825, "b000d3f9b16a7ba5257f4c959e72823c92e04413b07ef9e17db70b9f19cc4e2d"),
}
_TOP_FILL_DELTA_HEIGHTS = (185, 987, 1179, 1223, 1271, 1416, 1464, 1564, 1612, 1762, 1943, 3269, 3653,
                           3797, 4325, 5090, 5186, 5282, 5378, 5571, 5675, 8824, 8872, 8944, 9307)
_TOP_FILL_DELTA_FOOTPRINT = (
    (1207, 1255, 1400, 3637, 3781, 5266),
    (979, 1171, 1215, 3789, 4317, 5370, 6657, 6837),
)
_TOP_FILL_DELTA_BORES = (
    ((1746, 5659, 6387), (1754, 5667, 6395), (1818, 5707, 6459)),
    ((1927, 5555, 6533), (1935, 5563, 6541), (1999, 5603, 6605)),
)
_BOTTOM_FILL_DELTA_HEIGHTS = (3301, 3685, 3797, 4325, 5090, 5186, 5282, 5378, 5474, 5571,
                             5675, 6321, 6467, 6583, 6769, 8748, 8796, 8868, 9231)
_BOTTOM_FILL_DELTA_FOOTPRINT = (
    (1207, 1255, 1400, 3669, 3781, 5266),
    (979, 1171, 1215, 3789, 4317, 5370, 6575, 6761),
)
_BOTTOM_FILL_DELTA_BORES = (
    ((1746, 5659, 6305), (1754, 5667, 6313), (1818, 5707, 6377)),
    ((1927, 5555, 6451), (1935, 5563, 6459), (1999, 5603, 6523)),
)
_PLANAR_ROLLBACK = {
    "top": {
        9581: (*_TOP_FILL_DELTA_FOOTPRINT, _TOP_FILL_DELTA_HEIGHTS,
               *_TOP_FILL_DELTA_BORES[0], *_TOP_FILL_DELTA_BORES[1]),
        9517: ((1207, 1255, 1400, 3573, 3717, 6702),
               (979, 1171, 1215, 3725, 4253, 6193, 6662, 6806),
               (222, 987, 1179, 1223, 1271, 1416, 1464, 1564, 1612, 1762, 1943, 3205, 3589,
                3733, 4261, 6274, 6378, 6482, 6578, 6718, 6814, 8760, 8808, 8880, 9243),
               (1746, 5935, 6362), (1754, 5943, 6370), (1818, 6007, 6410),
               (1927, 6081, 6258), (1935, 6089, 6266), (1999, 6153, 6306)),
        9821: ((1207, 1255, 1400, 3637, 3781, 7006),
               (979, 1171, 1215, 3789, 4317, 6497, 6966, 7110),
               (185, 987, 1179, 1223, 1271, 1416, 1464, 1564, 1612, 1762, 1943, 3269, 3653,
                3797, 4325, 6578, 6682, 6786, 6882, 7022, 7118, 9064, 9112, 9184, 9547),
               (1746, 6227, 6666), (1754, 6235, 6674), (1818, 6299, 6714),
               (1927, 6373, 6562), (1935, 6381, 6570), (1999, 6445, 6610)),
    },
    "bottom": {
        9505: (*_BOTTOM_FILL_DELTA_FOOTPRINT, _BOTTOM_FILL_DELTA_HEIGHTS,
               *_BOTTOM_FILL_DELTA_BORES[0], *_BOTTOM_FILL_DELTA_BORES[1]),
    },
}


def require(condition,reason):
    if not condition:
        raise ValueError(reason)


def near(a,b):
    return isclose(a,b,rel_tol=0,abs_tol=1e-11)


def measured(data):
    archive = codecs()[0]["parse_archive"](data)
    streams = {name: member.expanded for name,member in archive.streams.items()}
    configs,_,_,files = config_records(streams,XML_PART,"PART",expected_slots=(0,))
    require(configs[0][0]=="Default" and len(files)==1,"Expected the single measured native part configuration")
    history = streams[HISTORY]
    selection = read_selection(history)
    require(selection is not None and selection["body_id"]==102,
            "Expected the measured native face reference to the source body")
    index = None if selection.get("plane") else selection["ordinal"] - 1
    if selection.get("point") is not None:
        require(selection["point"][2] > 0, "The native cylinder pick must have a positive height")
    roles = (offset + 6 + len(kind) for offset, kind in read_classes(history) if kind == "moDelFace_c")
    role, = roles
    require(any(name.offset == role and name.object_id == 43 for name in read_names(history)),
            "Expected the original editable native Delete and Patch feature")
    return archive, streams, selection, index


def _top_fill_height_slots(frame, depth, height, circles):
    """Validate the coordinate neighborhoods shared by the native resaves."""
    carrier = pack(">d", depth)
    anchors = {pack(">d", value): name for name, value in
               (("zero", 0.), ("stock", height), ("first bore", circles[0][1]), ("second bore", circles[1][1]))}
    after = {pack(">d", value): name for name, value in
             (("zero", 0.), ("negative zero", -0.), ("unit normal", 1.), ("negative normal", -1.))}
    expected = Counter({
        ("zero", "zero"): 4, ("zero", "negative zero"): 3, ("zero", "unit normal"): 2,
        ("zero", "negative normal"): 1, ("zero", "residual"): 2, ("zero", (30, 7)): 2,
        ("zero", (30, 11)): 1, ("stock", "zero"): 1, ("stock", "negative zero"): 2,
        ("stock", "negative normal"): 1, ("stock", (29, 29)): 1, ("stock", (30, 15)): 1,
        ("first bore", "zero"): 2, ("second bore", "zero"): 2,
    })
    contexts = Counter()
    positions = []
    start = 8
    while (at := frame.find(carrier, start)) != -1:
        tail = frame[at + 8:at + 16]
        suffix = after.get(tail)
        if suffix is None and len(tail) == 8:
            if tail[:3] in (b"\0\x1d\x01", b"\0\x1e\x01"):
                suffix = (tail[1], unpack_from(">I", tail, 4)[0])
            elif 0 < abs(unpack_from(">d", tail)[0]) < 1e-12:
                suffix = "residual"
        contexts[anchors.get(frame[at - 8:at]), suffix] += 1
        positions.append(at)
        start = at + 8
    require(contexts == expected, "The top-cap rollback coordinates differ from the measured resaves")
    return positions


def _planar_fill_rollback(frame, plane, old_stock, stock, old_circles, circles):
    require(b"TRANSMIT FILE (deltas)" in frame[:64],
            "The native planar tangent-fill rollback layout differs")
    before = (*old_stock, *old_circles[0], *old_circles[1])
    after = (*stock, *circles[0], *circles[1])
    groups = _PLANAR_ROLLBACK[plane].get(len(frame))
    if groups is not None:
        changes = zip(groups, before, after, strict=True)
    else:
        require(plane == "top" and old_stock[:2] == stock[:2] and old_circles == circles,
                "The native planar tangent-fill rollback layout differs")
        height_slots = _top_fill_height_slots(frame, old_stock[2], old_stock[1], old_circles)
        changes = [(height_slots, old_stock[2], stock[2])]
    result = bytearray(frame)
    for slots, old, new in changes:
        for at in slots:
            require(near(unpack_from(">d", frame, at)[0], old),
                    "The planar rollback geometry disagrees with the driving sketches")
            if old != new:
                pack_into(">d", result, at, new)
    return result


def _planar_fill_bore(graph, node, circles):
    curve = graph.nodes[graph.value(node, "basis_curve").target] if node.kind == 133 else node
    require(curve.kind in (31, 51), "Expected an original circular basis for the bore")
    center = graph.value(curve, VECTORS[curve.kind][0])
    radius = graph.value(curve, "radius")
    index, = (index for index, circle in enumerate(circles)
              if all(near(a, b) for a, b in zip((*center[:2], radius), circle, strict=True)))
    return index


def _resize_planar_fill(xt, payload, plane, old_stock, stock, old_circles, circles):
    """Update the saved solid and the linked rollback geometry used by feature editing."""
    codec = codecs()[1]
    guid = codec["ZLB_GUID"]
    raw, end = read_frame(payload, 0, guid)
    require(end < len(payload), "The planar tangent fill is missing its rollback partition")
    deltas, limit = read_frame(payload, end, guid)
    require(limit == len(payload), "Unexpected data after the planar tangent-fill rollback partition")
    rollback = _planar_fill_rollback(deltas, plane, old_stock, stock, old_circles, circles)
    graph = codec["decode"](xt, raw)
    counts = Counter(node.kind for node in graph.nodes.values())
    require(graph.encode(xt) == raw and {kind: counts[kind] for kind in (12,14,29,30,31,45,50,51,124,126,133)}
            == {12:1,14:8,29:8,30:12,31:4,45:8,50:7,51:2,124:8,126:8,133:2},
            "The planar tangent-fill topology differs from the measured solid")
    body, = (node for node in graph.nodes.values() if node.kind == 12)
    require(graph.value(body, "body_type") == 1, "The planar tangent fill requires one solid")
    width, height, old_depth = old_stock
    new_width, new_height, new_depth = stock
    spline_arrays = {}
    for node in graph.nodes.values():
        if node.kind != 126:
            continue
        array = graph.nodes[graph.value(node, "bspline_vertices").target]
        size = graph.value(node, "n_u_vertices") * graph.value(node, "n_v_vertices")
        require(array.kind == 45 and size in (16, 80) and graph.value(node, "vertex_dim") == 3
                and not graph.value(node, "rational") and len(graph.value(array, "vertices")) == 3 * size,
                "Expected the measured nonrational tangent-fill control points")
        coords = graph.value(array, "vertices")
        xs, ys = coords[::3], coords[1::3]
        if size == 16:
            sides = sum(all(near(point, edge) for point in values)
                        for values, edges in ((xs, (0., width)), (ys, (0., height))) for edge in edges)
            require(sides == 1, "The stock spline does not follow one original side")
            owner = None
        else:
            owner, = (index for index, (cx, cy, radius) in enumerate(old_circles)
                      if max(abs(x - cx) for x in xs) <= 1.1 * radius
                      and max(abs(y - cy) for y in ys) <= 1.1 * radius)
        spline_arrays[array.identity.target] = owner
    require(Counter(spline_arrays.values()) == {None: 4, 0: 2, 1: 2},
            "The planar fill control nets have unknown ownership")
    bore_owners = {node.identity.target: _planar_fill_bore(graph, node, old_circles)
                   for node in graph.nodes.values() if node.kind in (31, 51, 133)}

    def remap_xy(x, y, owner):
        if owner is None:
            return (x if width == new_width else x * new_width / width,
                    y if height == new_height else y * new_height / height)
        cx, cy, radius = old_circles[owner]
        u, v, new_radius = circles[owner]
        if (cx, cy, radius) == (u, v, new_radius):
            return x, y
        scale = new_radius / radius
        return u + (x - cx) * scale, v + (y - cy) * scale

    for node in graph.nodes.values():
        key = node.identity.target
        if node.kind == 45:
            coordinates = graph.value(node, "vertices").copy()
            for index in range(0, len(coordinates), 3):
                x, y, z = coordinates[index:index + 3]
                require(all(map(isfinite, (x, y, z))) and -1e-10 <= z <= old_depth + 1e-10,
                        "A tangent-fill control point is outside the measured stock")
                horizontal = remap_xy(x, y, spline_arrays[key])
                coordinates[index:index + 3] = (*horizontal, z if old_depth == new_depth else z * new_depth / old_depth)
            graph.set_value(node, "vertices", coordinates)
        owner = bore_owners.get(key)
        if node.kind in (31, 51) and old_circles[owner][2] != circles[owner][2]:
            graph.set_value(node, "radius", circles[owner][2])
        points = ("point_1", "point_2") if node.kind == 133 else VECTORS.get(node.kind, ())[:1]
        for field in points:
            x, y, z = graph.value(node, field)
            cap = near(z, old_depth)
            require(cap or near(z, 0.), "A native face anchor moved off the plate caps")
            graph.set_value(node, field, [*remap_xy(x, y, owner), new_depth if cap and old_depth != new_depth else z])
    result = graph.encode(xt)
    require(codec["decode"](xt, result).nodes == graph.nodes, "The planar tangent-fill solid failed readback")
    output = bytearray()
    for frame in (result, rollback):
        packet = compress(frame, 9)
        output.extend(pack("<I", len(packet) + 32) + guid + pack("<II", len(frame), len(packet)) + packet + bytes(8))
    return bytes(output)


def retarget_geometry(xt, payload, prior_hole, next_hole, old_depth, new_depth, *,
                      old_footprint=SEED[:2], new_footprint=SEED[:2], mode=1, other_bore=None, pad_only=False):
    graph_codec = codecs()[1]
    guid = graph_codec["ZLB_GUID"]
    raw, end = read_frame(payload, 0, guid)
    if end < len(payload):
        deltas, limit = read_frame(payload, end, guid)
        require(limit == len(payload) and b"TRANSMIT FILE (deltas)" in deltas[:64],
                "Unexpected data after the patched solid")
    graph = graph_codec["decode"](xt,raw)
    bodies = [node for node in graph.nodes.values() if node.kind == 12]
    require(graph.encode(xt)==raw and len(bodies)==1
            and graph.value(bodies[0], "body_type") == (3 if mode == 0 else 1)
            and sum(node.kind==14 for node in graph.nodes.values()) == (6 if pad_only else 8 if mode >= 2 else 7),
            "The stored Delete Face topology changed")
    counts = COUNTS if mode == 1 else {**COUNTS, 31: 4, 51: (2 if mode >= 2 else 1)}
    if pad_only:
        counts = {kind: counts[kind] for kind in (29, 30, 50)}
    geometry = body_geometry(graph, bodies[0], counts=counts)
    bore_replacements = ((prior_hole, next_hole),)
    if mode != 1:
        bore_replacements += (other_bore,)
    old_width, old_height = old_footprint
    new_width, new_height = new_footprint
    for node in geometry.values():
        field = VECTORS[node.kind][0]
        x, y, z = graph.value(node, field)
        cap = near(z, old_depth)
        require(cap or near(z, 0.), "The native shape anchor is outside the measured Pad")
        if node.kind in (31, 51):
            radius = graph.value(node, "radius")
            candidates = bore_replacements[:1] if mode == 0 and node.kind == 51 else bore_replacements
            (prior, next_values), = ((old, new) for old, new in candidates
                                     if all(near(a, b) for a, b in zip((x, y, radius), old, strict=True)))
            if prior[:2] != next_values[:2]:
                x, y = next_values[:2]
            if not near(prior[2], next_values[2]):
                graph.set_value(node, "radius", next_values[2])
        else:
            require(any(near(x, corner) for corner in (0., old_width))
                    and any(near(y, corner) for corner in (0., old_height)),
                    "The patched solid is outside the measured plate footprint")
            if old_width != new_width and near(x, old_width):
                x = new_width
            if old_height != new_height and near(y, old_height):
                y = new_height
        graph.set_value(node, field, [x, y, new_depth if cap and new_depth != old_depth else z])
    raw = graph.encode(xt)
    require(graph_codec["decode"](xt,raw).nodes==graph.nodes,"Edited native solid failed typed readback")
    packet = compress(raw,9)
    return pack("<I",len(packet)+32)+guid+pack("<II",len(raw),len(packet))+packet+bytes(8)


def retarget_selection(history, selection, target, depth, circle):
    start = selection["offset"]
    tail = bytearray(history[start:])
    if selection["point"] is None:
        # A native face pick stores a short topological reference. The native feature
        # editor writes the axis and radius when it replaces that pick with a cylinder.
        prefix = tail[:25]+pack("<H",len(CYLINDER))+CYLINDER
        tail = prefix+tail[27+len(SINGLE):]
        require(len(tail)==438 and unpack_from("<I",tail,288)[0]==0
                and unpack_from("<i",tail,304)[0]==-1
                and unpack_from("<4dI",tail,348)==(-1.,1.,1.,-1.,0)
                and unpack_from("<IH",tail,384) in ((115,178),(0,178)),
                "The newly inserted native face selector changed")
        pack_into("<I",tail,288,1)
        pack_into("<I",tail,304,0)
        tail[348:390] = pack("<11d", 0., depth, 1., -1., *circle[:2], depth, 0., 0., -1., circle[2])
    pack_into("<I",tail,202,target+1)
    pack_into("<d", tail, 356, depth)
    pack_into("<3d", tail, 380, *circle[:2], depth)
    if not near(unpack_from("<d", tail, 428)[0], circle[2]):
        pack_into("<d", tail, 428, circle[2])
    edited = history[:start]+tail
    check = read_selection(edited)
    require(check is not None and check["ordinal"]==target+1
            and all(near(a, b) for a, b in zip((*check["point"], check["radius"]), (*circle[:2], depth, circle[2]), strict=True)),
            "The edited cylinder selection failed native readback")
    return edited


def valid_layout(footprint, circles):
    width, height = footprint
    left, right = circles
    return (all(map(isfinite, (width, height, *left, *right))) and left[0] < right[0]
            and all(r > 1e-6 and min(x, y, width - x, height - y) > r + 1e-6 for x, y, r in circles)
            and hypot(left[0] - right[0], left[1] - right[1]) > left[2] + right[2] + 1e-6)


def _radius_caches(streams, keywords, pmi, before, after):
    _, _, _, files = config_records(streams, XML_PART, "PART", expected_slots=(0,))
    file, = files.values()
    leaf = PureWindowsPath(file.attrib["swPath"]).name.encode("utf-8")
    sketch = re.compile(rb'(<Sketch\b(?=[^>]*\bid="35")(?=[^>]*\bName="Sketch2")[^>]*>)(.*?)(</Sketch>)')
    match, = sketch.finditer(keywords)
    dimensions = match[2]
    updated = bytearray(pmi)
    for index, (old, new) in enumerate(zip(before, after, strict=True), 1):
        name = f"D{index}".encode("ascii")
        owner = f"<objID={10 + index}>".encode("ascii")
        qualified = owner + b"<config Name=Default,ID=0><component Name=" + leaf + b">"
        offset = caption_offset(pmi, name + b"@Sketch2", b"R<DIM>", b"Radial",
                                reference_owner=owner, qualified_owner=qualified)
        require(near(unpack_from(">d", pmi, offset)[0], old[2]), "The owned radial PMI value disagrees with Sketch2")
        pattern = re.compile(rb'(<Dimension Name="' + name + rb'">)(R[0-9]+\.[0-9]{2})(</Dimension>)')
        item, = pattern.finditer(dimensions)
        require(abs(float(item[2][1:]) - old[2] / .0254) <= .005 + 1e-12,
                "The indexed radius disagrees with Sketch2")
        if old[2] != new[2]:
            pack_into(">d", updated, offset, new[2])
            inches = (Decimal(str(new[2])) / Decimal(".0254")).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
            dimensions = dimensions[:item.start(2)] + f"R{inches:.2f}".encode("ascii") + dimensions[item.end(2):]
    return keywords[:match.start(2)] + dimensions + keywords[match.end(2):], bytes(updated)


def _terminal_name_end(history):
    role, = (at + 6 + len(kind) for at, kind in read_classes(history) if kind == "moDelFace_c")
    name, = (item for item in read_names(history) if item.offset == role and item.object_id == 43)
    encoded = wide(name.value)
    require(history.startswith(encoded, role + 2), "The original Delete Face name record moved")
    return role + 2 + len(encoded)


def _body_roster_start(config, mode):
    start, records = body_roster(config)
    require(records.keys() == {34, 42, 43} and records[34] == (101, 1, 1) and records[42] == (102, 1, 1)
            and records[43][0] in (103, 104) and records[43][1:] == (0, int(mode != 0)),
            "The active configuration body type disagrees with the Delete Face mode")
    return start


def _geometry_for_selection(xt, partition, before, after, index, target, mode, old_depth, depth,
                            old_footprint, footprint):
    # Patch and Delete use one remaining cylinder. With Delete the open rim pair follows the selection.
    next_cylinder = 1 - (index if mode >= 2 else target)
    next_rims = target if mode == 0 else index
    return retarget_geometry(
        xt, partition, before[1 - index], after[next_cylinder], old_depth, depth,
        old_footprint=old_footprint, new_footprint=footprint, mode=mode,
        other_bore=(before[index], after[next_rims]) if mode != 1 else None)


def _switch_mode(history, config, xt, prior_mode, mode, target, depth, footprint, circles, *, plane=None):
    from .native_fresh_delete_patch import starter

    starter_mode, starter_slot = (3, plane) if plane else (min(mode, 2), target)
    payload, title, (_, old_depth, *old_footprint), old_circles = starter(starter_mode, starter_slot, True)
    _, donor, selection, index = measured(payload)
    donor_history = donor[HISTORY]
    if plane:
        donor_history = write_cap(donor_history, selection, plane, depth)
        partition = _resize_planar_fill(xt, donor[PARTITION], plane, (*old_footprint, old_depth),
                                        (*footprint, depth), old_circles, circles)
    else:
        if index != target or selection["point"] is not None:
            donor_history = retarget_selection(donor_history, selection, target, depth, circles[target])
        if mode == 3:
            donor_history = write_tangent_mode(donor_history, read_selection(donor_history), mode)
        partition = _geometry_for_selection(xt, donor[PARTITION], old_circles, circles, index, target, mode,
                                            old_depth, depth, old_footprint, footprint)
    terminal = donor_history[_terminal_name_end(donor_history):]
    require(title.encode("utf-16-le") not in terminal, "A seed part name occurs in the Delete Face record")
    history = bytes(history[:_terminal_name_end(history)]) + terminal
    source_start = _body_roster_start(config, prior_mode)
    donor_start = _body_roster_start(donor[CONFIG], mode)
    config = config[:source_start+10] + donor[CONFIG][donor_start+10:donor_start+294] + config[source_start+294:]
    _body_roster_start(config, mode)
    return history, config, partition


def _upstream_partition(xt, position, depth, footprint, circles):
    kind, seed_depth, digest = _UPSTREAM_SEEDS[position]
    seed = (Path(__file__).with_name("native_trial") / f"delete-face-{kind}-partition.bin").read_bytes()
    require(sha256(seed).hexdigest() == digest, "The native rollback geometry seed failed verification")
    return retarget_geometry(xt, seed, _UPSTREAM_BORES[0], circles[0], seed_depth, depth,
                             old_footprint=_UPSTREAM_FOOTPRINT, new_footprint=footprint, mode=2,
                             other_bore=(_UPSTREAM_BORES[1], circles[1]), pad_only=position == 34)


def _terminal_partition(xt, config, mode, target, plane, depth, footprint, circles, driven):
    from .native_fresh_delete_patch import starter

    start, _ = body_roster(config, allow_pending_cache=True)
    terminal_id, = unpack_from("<I", config, start + 10)
    slot = int(terminal_id == 104) if mode == 0 else plane or target
    donor_mode = 3 if plane else min(mode, 2)
    payload, _, (_, seed_depth, *seed_footprint), seed_circles = starter(donor_mode, slot, driven)
    _, donor, _, donor_target = measured(payload)
    require(body_roster(donor[CONFIG])[1][43][0] == terminal_id, "The terminal native body has a different identity")
    if plane:
        return _resize_planar_fill(xt, donor[PARTITION], plane, (*seed_footprint, seed_depth),
                                   (*footprint, depth), seed_circles, circles)
    return _geometry_for_selection(xt, donor[PARTITION], seed_circles, circles, donor_target, target, mode,
                                   seed_depth, depth, seed_footprint, footprint)


def rewrite(data, xt, target_x, depth_mm=None, *, footprint_mm=None, circles_mm=None, new_mode=None, new_plane=None,
            next_rollback=_KEEP_POSITION):
    archive,streams,selection,index = measured(data)
    mode = selection["mode"]
    rolled = rollback_tip(streams[CONFIG], streams["Contents/CMgr"], mode)
    if next_rollback is _KEEP_POSITION:
        next_rollback = rolled
    moving = next_rollback != rolled
    next_mode = mode if new_mode is None else new_mode
    prior_plane = selection.get("plane")
    plane = (new_plane or prior_plane) if target_x is None else None
    require(new_plane is None or (target_x is None and new_plane in _PLANAR_ROLLBACK),
            "Choose one supported stock cap or bore")
    replace_plane = prior_plane != plane
    require(next_mode in (0, 1, 2, 3), "Choose a supported native Delete Face mode")
    require(not plane or next_mode == 3, "A planar stock cap requires Tangent Fill")
    switch = mode != next_mode
    switch_face_type = bool(prior_plane) != bool(plane)
    replace_body = switch_face_type or (switch and min(mode, next_mode) < 2)
    history = streams[HISTORY]
    profiles = native_profiles()
    rectangle, old_footprint = profiles["read_rectangle_history"](history)
    footprint = old_footprint if footprint_mm is None else tuple(size / 1000 for size in footprint_mm)
    old_circles = read_circles(history)
    driven = radius_slots(history)
    circles = old_circles if circles_mm is None else tuple(tuple(round(value / 1000, 15) for value in circle)
                                                            for circle in circles_mm)
    require(valid_layout(old_footprint, old_circles) and valid_layout(footprint, circles),
            "Keep two separate left-to-right bores clear of the rectangle edges")
    drive = pad_depth(history, read_names(history))
    depth = drive.value if depth_mm is None else depth_mm / 1000
    require(isfinite(depth) and depth > 1e-7, "Choose a positive finite Pad depth")
    resized = footprint != old_footprint
    depth_changed = depth != drive.value
    moved = circles != old_circles
    if switch_face_type:
        require(bool(driven), "Keep the two original driving bore radii when switching face types")
    if plane:
        target = None
    else:
        selected = [i for i, bore in enumerate(circles) if target_x is not None and near(target_x, bore[0])]
        require(len(selected) == 1, "Select one of the original cylindrical bore walls")
        target, = selected
    if rolled or moving:
        require(target == index and not (resized or moved or switch or replace_plane),
                "Keep the original sketch dimensions and Delete Face selection while changing the rollback position or Pad depth")
    require(moving or target != index or depth_changed or resized or moved or switch or replace_plane,
            "Change the bores, face selection, Delete Face mode or stock dimensions")
    if resized:
        carriers = profiles["RECTANGLE_CARRIERS"]
        # A native mode resave can insert one DWORD before the six linked Pad extents.
        pad_shift, = [shift for shift in (0, 4) if all(
            near(unpack_from("<d", history, rectangle.pad + offset + shift)[0], sign * old_footprint[axis])
            for axis, (_, pad) in enumerate(carriers) for offset, sign in pad)]
        history = profiles["transform_rectangle_history"](history, rectangle, old_footprint, footprint,
                                                           pad_shift=pad_shift)
    if moved:
        history = write_circles(history, old_circles, circles)
        if driven:
            history = write_driving_radii(history, driven, old_circles, circles)
    updates = {}
    if moving:
        if next_rollback:
            updates[PARTITION] = _upstream_partition(xt, next_rollback, depth, footprint, circles)
        else:
            if plane:
                history = write_cap(history, selection, plane, depth)
            updates[PARTITION] = _terminal_partition(xt, streams[CONFIG], mode, target, plane, depth,
                                                      footprint, circles, bool(driven))
    elif rolled:
        first, second = old_circles
        updates[PARTITION] = retarget_geometry(xt, streams[PARTITION], first, first, drive.value, depth,
                                               old_footprint=old_footprint, new_footprint=footprint, mode=2,
                                               other_bore=(second, second), pad_only=rolled == 34)
    elif plane and not replace_body:
        # Native Pad edits can leave the historical pick at its old height.
        # The typed cap selector identifies the face. Validate the active
        # partition against the actual Pad and move the pick with the new cap.
        history = write_cap(history, selection, plane, depth)
        source_partition, source_stock, source_circles = streams[PARTITION], (*old_footprint, drive.value), old_circles
        if replace_plane:
            from .native_fresh_delete_patch import starter

            require(bool(driven), "Keep the two original driving bore radii when changing caps")
            donor_data, _, (_, donor_depth, *donor_footprint), source_circles = starter(3, plane, True)
            _, donor, _, _ = measured(donor_data)
            source_partition, source_stock = donor[PARTITION], (*donor_footprint, donor_depth)
        updates[PARTITION] = _resize_planar_fill(xt, source_partition, plane, source_stock,
                                                (*footprint, depth), source_circles, circles)
    elif not replace_body:
        if target != index:
            history = retarget_selection(history, selection, target, depth, circles[target])
        if switch:
            history = write_tangent_mode(history, read_selection(history), next_mode)
        if target != index or depth_changed or resized or moved:
            updates[PARTITION] = _geometry_for_selection(xt, streams[PARTITION], old_circles, circles, index, target, mode,
                                                         drive.value, depth, old_footprint, footprint)
    keywords, pmi = (streams[name] for name in (KEYWORDS, PMI))
    if depth_changed:
        history = bytearray(history)
        for offset, sign in DEPTH_COPIES:
            pack_into("<d", history, drive.offset + offset, sign * depth)
        keywords = write_depth_index(keywords, drive.value, depth)
        pmi = rewrite_pad_pmi(pmi, drive.value, depth)
    if resized:
        keywords = profiles["rewrite_rectangle_index"](keywords, *footprint)
        pmi = bytearray(pmi)
        for (name, owner), old, new in zip(((b"D2@Sketch1", b"<objID=11>"), (b"D1@Sketch1", b"<objID=10>")),
                                          old_footprint, footprint, strict=True):
            offset = caption_offset(pmi, name, b"<DIM>", reference_owner=owner)
            require(near(unpack_from(">d", pmi, offset)[0], old), "A native rectangle dimension differs from its PMI value")
            pack_into(">d", pmi, offset, new)
    if depth_changed or resized:
        pose = Pose(IDENTITY, ZERO)
        before = envelope(pose, (*old_footprint, drive.value))
        after = envelope(pose, (*footprint, depth))
        require(streams[HEADER] == streams["Header2"], "The native model header copies disagree")
        header = write_bounds(streams[HEADER], (len(streams[HEADER]) - 160,), before, after)
        updates.update({HEADER: header, "Header2": header,
                        CONFIG: write_bounds(streams[CONFIG], range(2390, 2450), before, after),
                        LIGHTWEIGHT: write_bounds(streams[LIGHTWEIGHT], (4,), before, after)})
    if driven and moved:
        keywords, pmi = _radius_caches(streams, keywords, pmi, old_circles, circles)
    if depth_changed or resized or (driven and moved):
        updates.update({KEYWORDS: keywords, PMI: bytes(pmi)})
    if replace_body:
        history, updates[CONFIG], updates[PARTITION] = _switch_mode(
            history, updates.get(CONFIG, streams[CONFIG]), xt, mode, next_mode, target, depth, footprint, circles,
            plane=plane)
    if moving:
        from .native_delete_patch_rollback import MANAGER, move

        updates[CONFIG], history, updates[MANAGER] = move(
            updates.get(CONFIG, streams[CONFIG]), history, streams[MANAGER], rolled, next_rollback, mode)
    updates[HISTORY] = bytes(history)
    output = codecs()[0]["rewrite_archive"](archive, updates, relocate=True)
    if replace_body or prior_plane or rolled or moving:
        codec = codecs()[0]
        output = omit_display(codec, codec["parse_archive"](output))
    _, saved, saved_selection, saved_target = measured(output)
    require(saved_target == target and pad_depth(saved[HISTORY], read_names(saved[HISTORY])).value == depth
            and saved_selection["mode"] == next_mode
            and saved_selection.get("plane") == plane
            and (not plane or saved_selection.get("height") ==
                 (selection["height"] if next_rollback else depth if plane == "top" else 0.))
            and rollback_tip(saved[CONFIG], saved["Contents/CMgr"], next_mode) == next_rollback
            and bool(radius_slots(saved[HISTORY])) == bool(driven)
            and profiles["read_rectangle_history"](saved[HISTORY])[1] == footprint
            and all(near(a, b) for written, expected in zip(read_circles(saved[HISTORY]), circles, strict=True)
                    for a, b in zip(written, expected, strict=True)),
            "The written stock or bore geometry failed native readback")
    return output


def live_footprint(pad):
    import Part

    from .body_transform import matches_solid

    outline = pad.Profile[0]
    names = {"DistanceX": "D2", "DistanceY": "D1"}
    counts = Counter(constraint.Type for constraint in outline.Constraints)
    require(outline.Placement.isIdentity() and not outline.ExternalGeometry and outline.FullyConstrained
            and outline.GeometryCount == 4 and counts == {"Coincident": 5, "Horizontal": 2, "Vertical": 2,
                                                         "DistanceX": 1, "DistanceY": 1}
            and all(edge.TypeId == "Part::GeomLineSegment" and not outline.getConstruction(index)
                    for index, edge in enumerate(outline.Geometry)),
            "Use a fully constrained origin rectangle with two driving lengths")
    values = {}
    for index, constraint in enumerate(outline.Constraints):
        if constraint.Type in names:
            name = names[constraint.Type]
            require(outline.getDriving(index) and outline.getActive(index) and constraint.Name in ("", name),
                    "Keep the original driving width and height")
            values[name] = abs(outline.getDatum(index).Value)
    width, height = values["D2"], values["D1"]
    require(matches_solid(pad.Shape, Part.makeBox(width, height, pad.Length.Value)),
            "Keep the measured rectangular Pad at the origin")
    return width, height


def live_circles(cut, *, allow_unnamed=False):
    sketch = cut.Profile[0]
    require(sketch.Placement.isIdentity() and not sketch.ExternalGeometry and sketch.GeometryCount == 2
            and all(curve.TypeId == "Part::GeomCircle" and not sketch.getConstruction(index)
                and abs(curve.Center.z) < 1e-8 and abs(curve.Axis.x) < 1e-8 and abs(curve.Axis.y) < 1e-8
                and near(curve.Axis.z, 1.) for index, curve in enumerate(sketch.Geometry)),
            "Use the two planar circles in the original cut sketch")
    circles = sorted(enumerate(sketch.Geometry), key=lambda item: item[1].Center.x)
    if sketch.Constraints:
        constraints = {constraint.First: (index, constraint) for index, constraint in enumerate(sketch.Constraints)}
        require(sketch.ConstraintCount == 2 and constraints.keys() == {index for index, _ in circles},
                "Use the original two driving radius constraints")
        for name, (geometry_index, curve) in zip(("D1", "D2"), circles, strict=True):
            index, constraint = constraints[geometry_index]
            require(constraint.Type == "Radius" and (constraint.Name == name or allow_unnamed and not constraint.Name)
                    and sketch.getDriving(index) and sketch.getActive(index)
                    and near(sketch.getDatum(index).Value, curve.Radius), "Keep each driving radius bound to its original circle")
    return tuple((curve.Center.x, curve.Center.y, curve.Radius) for _, curve in circles)


def signature(body, *, include_depth=False, stock_edit=False, circle_edit=False, terminal=None, include_position=True):
    from . import fctree

    tip = terminal if terminal is not None else body.Tip
    require(tip is not None and isinstance(getattr(tip,"Proxy",None),DeletePatch),
            "Expected the original editable Delete and Patch feature")
    properties = fctree.body_data(body, stop_at_tip=terminal is None)
    properties["features"][-1].pop("volume",None)
    if not include_depth:
        cut = tip.BaseFeature
        pad = cut.BaseFeature
        features = {feature["name"]: feature for feature in properties["features"]}
        require(cut.TypeId == "PartDesign::Pocket" and pad.TypeId == "PartDesign::Pad"
                and features[cut.Label].get("type") == "Pocket" and features[pad.Label].get("type") == "Pad",
                "Expected the original driving Pad and through Cut")
        features[pad.Label].pop("length", None)
        features[pad.Label].pop("volume", None)
        features[cut.Label].pop("volume", None)
        if stock_edit:
            outline = features[pad.Profile[0].Label]
            outline.pop("geometry")
            for constraint in outline["constraints"]:
                if constraint["kind"] in ("distance_x", "distance_y"):
                    constraint.pop("value")
        if circle_edit:
            sketch = cut.Profile[0]
            profile = features[sketch.Label]
            profile.pop("geometry")
            for constraint in profile["constraints"]:
                if constraint["kind"] == "radius":
                    constraint.pop("value")
            profile["bore_order"] = [identifier for _, identifier in sorted(
                (curve.Center.x, sketch.getGeometryId(index)) for index, curve in enumerate(sketch.Geometry)
                if curve.TypeId == "Part::GeomCircle")]
    placement = [(obj.Name,obj.Label,obj.TypeId,str(obj.Placement),list(obj.ExpressionEngine))
                 for obj in (body,*body.Group)]
    data = (properties,placement,tip.BaseFeature.Name,tip.Name)
    if terminal is not None:
        if include_position:
            data += (body.Tip.Name,)
        data += (feature_mode(terminal), terminal.SelectedFace[1])
    return sha256(json.dumps(data,sort_keys=True).encode()).hexdigest()


def timeline_terminal(body):
    if body.Group and isinstance(getattr(body.Group[-1], "Proxy", None), DeletePatch):
        return body.Group[-1]
    return body.Tip


def editable_depth_properties(body):
    """Allow the Pad driver and the derived shapes which it changes."""
    pad = timeline_terminal(body).BaseFeature.BaseFeature
    permitted = {obj.Name: {"Shape", "AddSubShape"} for obj in (body, *body.Group)}
    permitted[body.Name].add("_GroupTouched")
    permitted[pad.Name].add("Length")
    return permitted


def source_state(body, path, *, assembly_context=False):
    terminal = timeline_terminal(body)
    if not isinstance(getattr(terminal,"Proxy",None),DeletePatch):
        return
    try:
        data = read_source(path)
        _, streams, record, index = measured(data)
        rolled = rollback_tip(streams[CONFIG], streams["Contents/CMgr"], record["mode"])
        require(feature_mode(terminal) == record["mode"],
                "The editable Delete Face choice differs from its native record")
        drive = pad_depth(streams[HISTORY], read_names(streams[HISTORY]))
        _, footprint = native_profiles()["read_rectangle_history"](streams[HISTORY])
        circles = read_circles(streams[HISTORY])
        cut = terminal.BaseFeature
        pad = cut.BaseFeature
        active = terminal if assembly_context else {None: terminal, 34: pad, 42: cut}[rolled]
        require(body.Tip == active,
                "The editable timeline differs from the saved native rollback")
        shape = cut.Shape
        face = selected_face(terminal)
        if record.get("plane"):
            plane = stock_cap(shape, face)
            require(plane == record["plane"],
                    "The selected stock cap disagrees with the native extrusion")
        else:
            require(same_circle(cylinder_data(face), tuple(value * 1000 for value in circles[index])),
                    "The original selected face disagrees with the measured native ordinal")
        bounds = shape.BoundBox
        require(len(shape.Faces)==8 and all(near(a,b) for a,b in
                zip((bounds.XLength,bounds.YLength,bounds.ZLength), (value * 1000 for value in (*footprint, drive.value)),
                    strict=True)),
                "Expected the measured upstream part")
        stock_edit = pad.Profile[0].FullyConstrained
        if stock_edit:
            live_footprint(pad)
        measured_circles = tuple(tuple(value * 1000 for value in circle) for circle in circles)
        require(valid_layout(footprint, circles), "The native bores must stay clear of the stock and each other")
        circle_edit = False
        if stock_edit:
            try:
                circle_edit = all(same_circle(actual, expected) for actual, expected in
                                  zip(live_circles(cut), measured_circles, strict=True))
            except ValueError:
                pass
        state = (signature(body, terminal=terminal) if rolled else
                 signature(body, stock_edit=stock_edit, circle_edit=circle_edit))
        timeline = signature(body, terminal=terminal, include_position=False)
    except (AttributeError,KeyError,OSError,TypeError,ValueError,ParseError):
        return
    return {MARKER: state, SOURCE: sha256(data).hexdigest(), TIMELINE: timeline}


def remember(doc, body, path):
    state = source_state(body, path)
    if state is not None:
        doc.Meta = {**doc.Meta, **state}


def write(doc, body, target):
    write_from_source(body, target, doc.Meta["FreeWorksSource"], doc.Meta)


def write_from_source(body, target, path, source, *, assembly_context=False):
    from . import part
    from .sw2fc import xt

    state = source.get(MARKER)
    data = read_source(path)
    require(sha256(data).hexdigest()==source.get(SOURCE),"The native Delete and Patch source changed since Open")
    _, streams, selection, _ = measured(data)
    rolled = rollback_tip(streams[CONFIG], streams["Contents/CMgr"], selection["mode"])
    terminal = timeline_terminal(body)
    require(isinstance(getattr(terminal, "Proxy", None), DeletePatch), "Keep the original editable Delete Face feature")
    cut = terminal.BaseFeature
    pad = cut.BaseFeature
    tips = {terminal.Name: None, pad.Name: 34, cut.Name: 42}
    require(body.Tip is not None and body.Tip.Name in tips, "Choose the Pad, Cut, or end of this timeline")
    if assembly_context:
        # Assembly links show the resolved body even when the sibling file is rolled back.
        require(body.Tip == terminal, "Keep the resolved assembly component at the end of its tree")
        target_tip = rolled
    else:
        target_tip = tips[body.Tip.Name]
    moving = target_tip != rolled
    footprint = None
    circles = None
    if moving:
        require(signature(body, terminal=terminal, include_position=False) == source.get(TIMELINE),
                "Keep the original editable features and selections while changing the rollback position")
    elif rolled:
        require(signature(body, terminal=terminal) == state,
                "Keep the original features and rollback position while changing the Pad depth")
    elif signature(body, stock_edit=True, circle_edit=True) == state:
        footprint = live_footprint(pad)
        circles = live_circles(cut)
    elif signature(body, stock_edit=True) == state:
        footprint = live_footprint(pad)
    else:
        require(signature(body) == state or signature(body, include_depth=True) == state,
                "Keep both original bore identities, their left-to-right order and the editable stock feature tree")
    mode = feature_mode(terminal)
    face = selected_face(terminal)
    selected = cylinder_data(face)
    plane = stock_cap(cut.Shape, face)
    require(selected is not None or plane, "Select a supported Delete Face reference")
    saved_depth = pad_depth(streams[HISTORY], read_names(streams[HISTORY])).value
    if moving or not rolled or not near(pad.Length.Value / 1000, saved_depth):
        data = rewrite(data, xt, selected[0] / 1000 if selected else None, pad.Length.Value,
                       footprint_mm=footprint, circles_mm=circles, new_mode=mode, new_plane=plane, next_rollback=target_tip)
    target.write_bytes(data)
    (_, native, _), = part.exact_bodies(str(target),use_bridge=False)
    expected = {None: terminal, 34: pad, 42: cut}[target_tip].Shape if assembly_context else body.Shape
    require(matches_result(expected,native,2 if target_tip else mode),
            "The saved native Delete Face result differs from FreeCAD")
