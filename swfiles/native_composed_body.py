# SPDX-License-Identifier: LGPL-2.1-or-later
"""Edit the measured native Mirror, Move and Scale stack in one archive rewrite."""

from collections import Counter
from hashlib import sha256
import json
from math import hypot, isfinite
from struct import pack, pack_into, unpack_from
from xml.etree.ElementTree import ParseError
from zlib import compress, decompressobj

from .native_body_mirror import COUNTS, DEPTH_COPIES, KEEP, VECTORS, body_geometry, container
from .native_body_mirror import pad_depth, write_depth_index
from .native_body_position import CONFIG, HEADER, HISTORY, KEYWORDS, PARTITION, codecs, near, read_source, require
from .native_body_position import write_bounds, write_keyword_index
from .native_composed_profile import DEFAULT_PROFILE, MIN_CLEARANCE, native_profiles, section, valid_profile
from .native_named_configuration_records import XML_PART, config_records
from .sldtree.archive import read_classes, read_names


MARKER = "FreeWorksNativeComposedBodyState"
SOURCE = "FreeWorksNativeComposedBodySource"
PROFILE_STATE = "FreeWorksNativeComposedProfileState"
OVERRIDES = "Contents/CnfgObjs"
# Each measured native origin view stores its own image origin, margins and extent.
VIEW_BOUNDS = {
    2: ((287, 0, -.1), (295, 1, 2.1), (434, 0, 1.1), (442, 0, -1.1),
        (450, 1, 1.1), (458, 1, -1.1), (481, 0, 1.), (489, 1, 1.)),
    3: ((283, 0, -.1), (299, 2, -.1), (477, 0, 1.1), (485, 0, -1.1),
        (493, 2, 1.1), (501, 2, -1.1), (524, 0, 1.), (540, 2, 1.)),
    4: ((295, 1, 2.1), (303, 2, 2.1), (481, 2, 1.1), (489, 2, -1.1),
        (497, 1, 1.1), (505, 1, -1.1), (536, 1, 1.), (544, 2, 1.)),
}
MIRROR_BOUNDS = ((179, 2, 1.1), (187, 2, -1.1), (195, 1, 1.1), (203, 1, -1.1))


def supported_edit(translation, factor, depth, profile=DEFAULT_PROFILE):
    return (len(translation) == 3 and all(map(isfinite, translation))
            and valid_profile(profile) and translation[0] - 2 * profile[0] > MIN_CLEARANCE
            and 0 < translation[1] <= .030 and 0 < translation[2] <= .030
            and isfinite(factor) and 1.0 <= factor <= 1.625
            and isfinite(depth) and depth > 0)


def envelope(translation, factor, depth, copy=False, profile=DEFAULT_PROFILE):
    x, y, z = translation
    width, height = profile[:2]
    lower = (-width * factor if copy else 0., 0., 0.)
    upper = tuple(factor * value for value in (x, height + y, depth + z))
    center = tuple((start + end) / 2 for start, end in zip(lower, upper, strict=True))
    half = tuple((end - start) / 2 for start, end in zip(lower, upper, strict=True))
    return (*center, *upper, *lower, hypot(*half))


def set_number(payload, offset, previous, target):
    require(near(unpack_from("<d", payload, offset)[0], previous),
            f"Native history value at {offset} differs from the measured geometry")
    if previous != target:
        pack_into("<d", payload, offset, target)


def view_extent(bounds, axis, multiplier):
    low, high = bounds[6 + axis], bounds[3 + axis]
    if low == 0. or multiplier == 1.:
        return bounds[axis] * multiplier
    half = (high - low) / 2
    if multiplier == -.1:
        return low - .1 * half
    if multiplier == 2.1:
        return high + .1 * half
    return half * multiplier


def view_history(payload, old_bounds, new_bounds):
    axes = {row.object_id: row.offset for row in read_names(payload)
            if row.object_id in VIEW_BOUNDS and row.value in ("Front Plane", "Top Plane", "Right Plane")}
    mirrors = [offset for offset, name in read_classes(payload) if name == "moPlaneRef_w"]
    require(axes.keys() == VIEW_BOUNDS.keys() and len(mirrors) == 1,
            "Could not bind the original native view and mirror records")
    for identity, fields in VIEW_BOUNDS.items():
        for offset, axis, multiplier in fields:
            set_number(payload, axes[identity] + offset,
                       view_extent(old_bounds, axis, multiplier), view_extent(new_bounds, axis, multiplier))

    # SOLIDWORKS can preserve the mirror preview's previous extents on an upstream Pad edit.
    # Its symmetric rectangle still identifies the cache independently of the active solid bounds.
    mirror = mirrors[0]
    z, reflected_z, y, reflected_y = unpack_from("<4d", payload, mirror + MIRROR_BOUNDS[0][0])
    require(isfinite(z) and isfinite(y) and z > 0 and y > 0 and z == -reflected_z and y == -reflected_y,
            "The native mirror preview extent record changed")
    for offset, axis, multiplier in MIRROR_BOUNDS:
        previous = unpack_from("<d", payload, mirror + offset)[0]
        if old_bounds[axis] != new_bounds[axis] or not near(previous, old_bounds[axis] * multiplier):
            pack_into("<d", payload, mirror + offset, new_bounds[axis] * multiplier)


def transform_history(payload, layout, drive, previous, current, old_factor, factor, depth,
                      old_profile, profile):
    output = bytearray(payload)
    for relative, sign in DEPTH_COPIES:
        set_number(output, drive.offset + relative, drive.value * sign, depth * sign)
    for offsets in layout.move_translation_offsets:
        for offset, old, new in zip(offsets, previous, current, strict=True):
            set_number(output, offset, old, new)
    for axis, origin in enumerate(layout.move_scalar_offsets):
        for offset in (origin, *layout.move_presentation_offsets[axis]):
            set_number(output, offset, previous[axis], current[axis])
    for offset in layout.scale_history_offsets:
        set_number(output, offset, old_factor, factor)
    view_history(output, envelope(previous, old_factor, drive.value, layout.copy, old_profile),
                 envelope(current, factor, depth, layout.copy, profile))
    return native_profiles()["transform_motion_presentation"](output, layout.move_scalar_offsets, old_profile,
                                                              profile, previous, current, drive.value, depth)


def transform_overrides(payload, layout, old_factor, factor):
    output = bytearray(payload)
    for offset in layout.scale_override_offsets:
        set_number(output, offset, old_factor, factor)
    return bytes(output)


def in_witness(graph, nodes, translation, factor, depth, mirrored, profile):
    width, height, bore_x, bore_y, radius = profile
    for node in nodes.values():
        circle = node.kind in (31, 51)
        if circle and not near(graph.value(node, "radius"), radius * factor):
            return False
        allowed_x = (bore_x,) if circle else (0., width)
        allowed_y = (bore_y,) if circle else (0., height)
        vector = graph.value(node, VECTORS[node.kind][0])
        point = [value / factor - offset for value, offset in zip(vector, translation, strict=True)]
        if mirrored:
            point[0] = -point[0]
        if not all(any(near(value, bound) for bound in bounds) for value, bounds in
                   zip(point, (allowed_x, allowed_y, (0., depth)), strict=True)):
            return False
    return True


def transform_partition(xt, payload, old_translation, old_factor, old_depth, translation, factor, depth, copy,
                        old_profile=DEFAULT_PROFILE, profile=DEFAULT_PROFILE):
    graph_codec = codecs()[1]
    guid = graph_codec["ZLB_GUID"]
    require(len(payload) >= 36 and payload[4:20] == guid, "Missing native composed body Parasolid frame")
    length, = unpack_from("<I", payload)
    expanded, packed = unpack_from("<II", payload, 20)
    require(length == packed + 32 and length + 4 <= len(payload) and 0 < expanded < 500_000
            and payload[28 + packed:length + 4] == bytes(8), "Unexpected native composed body solid framing")
    inflater = decompressobj()
    raw = inflater.decompress(payload[28:28 + packed], expanded + 1)
    require(inflater.eof and not inflater.unused_data and len(raw) == expanded,
            "Could not inflate the final native Scale solids")
    graph = graph_codec["decode"](xt, raw)
    inventory = Counter(node.kind for node in graph.nodes.values())
    multiplier = 3 if copy else 2
    require(graph.encode(xt) == raw and inventory[12] == multiplier and inventory[14] == 7 * multiplier
            and all(inventory[kind] == multiplier * count for kind, count in COUNTS.items()),
            "Expected the measured seven-face native body roles")
    bodies = [body_geometry(graph, node) for node in graph.nodes.values() if node.kind == 12]
    require(len(set().union(*(nodes.keys() for nodes in bodies))) == sum(map(len, bodies)),
            "Final solid entities are shared across native body owners")
    zero = (0., 0., 0.)
    transforms = [(zero, zero, False), (old_translation, translation, True)]
    if copy:
        transforms.append((zero, zero, True))
    matched = []
    for previous, current, mirrored in transforms:
        options = [index for index, nodes in enumerate(bodies)
                   if in_witness(graph, nodes, previous, old_factor, old_depth, mirrored, old_profile)]
        require(len(options) == 1 and options[0] not in matched,
                "Could not match the unique retained and translated native body roles")
        matched.append(options[0])

    ratio = factor / old_factor
    depth_shift = factor * (depth - old_depth)
    changes = tuple(factor * (new - old) for old, new in zip(old_profile, profile, strict=True))
    for index, (previous, current, mirrored) in zip(matched, transforms, strict=True):
        nodes = bodies[index]
        displacement = tuple(factor * (new - old) for old, new in zip(previous, current, strict=True))
        x_sign = -1 if mirrored else 1
        for node in nodes.values():
            field = VECTORS[node.kind][0]
            point = graph.value(node, field)
            updated = [ratio * axis + delta for axis, delta in zip(point, displacement, strict=True)]
            circle = node.kind in (31, 51)
            if circle:
                if changes[2]:
                    updated[0] += x_sign * changes[2]
                if changes[3]:
                    updated[1] += changes[3]
            else:
                if changes[0] and near(x_sign * (point[0] / old_factor - previous[0]), old_profile[0]):
                    updated[0] += x_sign * changes[0]
                if changes[1] and near(point[1] / old_factor - previous[1], old_profile[1]):
                    updated[1] += changes[1]
            if depth_shift and near(point[2] / old_factor - previous[2], old_depth):
                updated[2] += depth_shift
            graph.set_value(node, field, updated)
            if circle:
                graph.set_value(node, "radius", graph.value(node, "radius") * ratio + changes[4])
        require(in_witness(graph, nodes, current, factor, depth, mirrored, profile), "Native solid failed updated role validation")
    raw = graph.encode(xt)
    require(graph_codec["decode"](xt, raw).nodes == graph.nodes, "Updated native solid failed typed readback")
    result = compress(raw, 9)
    return pack("<I", len(result) + 32) + guid + pack("<II", len(raw), len(result)) + result + bytes(8)


def recipe(data):
    from .sldtree.reader import decode_composed_body_streams

    parsed = codecs()[0]["parse_archive"](data)
    streams = {name: member.expanded for name, member in parsed.streams.items()}
    configs, active, _, files = config_records(streams, XML_PART, "PART", expected_slots=(0,))
    require(configs[active][0] == "Default" and len(files) == 1,
            "Expected the measured single native part configuration")
    layout = decode_composed_body_streams(streams, allow_copy=True)
    require(layout is not None, "Expected the measured Mirror, Move and Scale body roles")
    history = streams[HISTORY]
    return streams, layout, pad_depth(history, read_names(history))


def rewrite(data, xt, translation, factor, depth=None, profile=None):
    streams, layout, drive = recipe(data)
    previous, old_factor = layout.translation_si, layout.uniform_factor
    profiles = native_profiles()
    old_profile = profiles["read_profile_history"](streams[HISTORY])
    profile = old_profile if profile is None else tuple(
        old if near(old, new) else new for old, new in zip(old_profile, profile, strict=True))
    depth = drive.value if depth is None else depth
    require(supported_edit(previous, old_factor, drive.value, old_profile)
            and supported_edit(translation, factor, depth, profile),
            "Choose a valid sketch profile, positive Pad depth, separated bodies and supported Scale")
    if translation == previous and factor == old_factor and depth == drive.value and profile == old_profile:
        return data
    before = envelope(previous, old_factor, drive.value, layout.copy, old_profile)
    after = envelope(translation, factor, depth, layout.copy, profile)
    rewritten = {name: streams[name] for name in KEEP}
    transformed = transform_history(streams[HISTORY], layout, drive, previous, translation, old_factor, factor, depth,
                                    old_profile, profile)
    if profile != old_profile:
        transformed = profiles["transform_profile_history"](transformed, old_profile, profile)
    rewritten[HISTORY] = transformed
    rewritten[OVERRIDES] = transform_overrides(streams[OVERRIDES], layout, old_factor, factor)
    # A native in-assembly save can insert one 40-byte context record before these same local bounds.
    rewritten[CONFIG] = write_bounds(streams[CONFIG], (2408, 2448), before, after)
    header = write_bounds(streams[HEADER], (len(streams[HEADER]) - 160,), before, after)
    rewritten[HEADER] = rewritten["Header2"] = header
    rewritten[PARTITION] = transform_partition(xt, streams[PARTITION], previous, old_factor, drive.value,
                                               translation, factor, depth, layout.copy, old_profile, profile)
    rewritten[KEYWORDS] = write_keyword_index(streams[KEYWORDS], layout.feature_names[1], previous, translation,
                                             identifier=layout.source_feature_ids[1])
    if depth != drive.value:
        rewritten[KEYWORDS] = write_depth_index(rewritten[KEYWORDS], drive.value, depth)
    if profile != old_profile:
        rewritten[KEYWORDS] = profiles["rewrite_profile_index"](rewritten[KEYWORDS], profile)
    output = container()["build"](rewritten)
    verified, replacement_layout, replacement_drive = recipe(output)
    actual_profile = profiles["read_profile_history"](verified[HISTORY])
    require(verified == rewritten and replacement_layout.copy == layout.copy and replacement_layout.translation_si == translation
            and replacement_layout.uniform_factor == factor and replacement_drive.value == depth
            and all(near(value, expected) for value, expected in zip(actual_profile, profile, strict=True)),
            "Edited native body stack failed archive readback")
    return output


def stack(body):
    from .body_transform import BodyMirror, MoveCopyBody, UniformScale

    scale = body.Tip
    move = getattr(scale, "BaseFeature", None)
    mirror = getattr(move, "BaseFeature", None)
    roles = ["reflected", "seed"]
    if getattr(move, "KeepOriginal", False):
        roles = ["reflected", "reflected_copy", "seed"]
    return (mirror, move, scale) if (
        isinstance(getattr(mirror, "Proxy", None), BodyMirror)
        and isinstance(getattr(move, "Proxy", None), MoveCopyBody)
        and isinstance(getattr(scale, "Proxy", None), UniformScale)
        and tuple(getattr(move, "SelectedBodyRoles", ())) == ("reflected",)
        and sorted(getattr(scale, "SelectedBodyRoles", ())) == roles
    ) else None


def signature(body, operations, *, include_depth=False, include_profile=True):
    from . import fctree

    mirror, move, scale = operations
    require(mirror.BaseFeature is not None and mirror.MirrorPlane is not None,
            "Expected the original Mirror feature and its datum plane")
    tree = fctree.body_data(body)
    cut = mirror.BaseFeature
    pad = cut.BaseFeature
    rectangle, bore = (feature.Profile[0] for feature in (pad, cut))
    for feature in tree["features"]:
        if feature["name"] in (move.Label, scale.Label):
            feature.pop("volume", None)
        if not include_depth and feature["name"] in (pad.Label, cut.Label, mirror.Label):
            if feature["name"] == pad.Label:
                feature.pop("length", None)
            feature.pop("volume", None)
        if not include_profile and feature["name"] == rectangle.Label:
            for edge in feature["geometry"]:
                for endpoint in ("start", "end"):
                    edge[endpoint] = [bool(value) for value in edge[endpoint]]
            for constraint in feature["constraints"]:
                if constraint["kind"] in {"distance_x", "distance_y"}:
                    constraint.pop("value", None)
        if not include_profile and feature["name"] == bore.Label:
            for curve in feature["geometry"]:
                curve.pop("center", None)
                curve.pop("radius", None)
    locations = [(obj.Name, obj.Label, obj.TypeId, str(obj.Placement), list(obj.ExpressionEngine))
                 for obj in (body, *body.Group)]
    dependencies = [(obj.Name, obj.BaseFeature.Name, bool(obj.Suppressed)) for obj in operations]
    state = (tree, locations, dependencies, mirror.MirrorPlane.Name, bool(move.KeepOriginal), bool(body.AllowCompound))
    return sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()


def source_state(body, source):
    operations = stack(body)
    require(operations is not None, "Expected the original composed body operations")
    data = read_source(source)
    streams, _, _ = recipe(data)
    baseline = signature(body, operations)
    native_profile = native_profiles()["read_profile_history"](streams[HISTORY])
    mirror = operations[0]
    cut, pad = mirror.BaseFeature, mirror.BaseFeature.BaseFeature
    live_profile = section(pad.Profile[0], cut.Profile[0])
    require(all(near(a, b) for a, b in zip(native_profile, live_profile, strict=True)),
            "Native and reconstructed sketch profiles disagree")
    profile_state = signature(body, operations, include_profile=False)
    return {MARKER: baseline, SOURCE: sha256(data).hexdigest(), PROFILE_STATE: profile_state}


def remember(doc, body, source):
    try:
        state = source_state(body, source)
    except (AttributeError, KeyError, OSError, TypeError, ValueError, ParseError):
        return
    doc.Meta = {**doc.Meta, **state}


def write(doc, body, target):
    write_body(body, target, doc.Meta["FreeWorksSource"], doc.Meta)


def write_body(body, target, source, state):
    from . import part
    from .body_transform import matches_body_set
    from .sw2fc import xt

    operations = stack(body)
    require(operations is not None, "Expected the original composed body operations")
    mirror, move, scale = operations
    cut, pad = mirror.BaseFeature, mirror.BaseFeature.BaseFeature
    require(pad.TypeId == "PartDesign::Pad", "Expected the original driving Pad")
    profile = section(pad.Profile[0], cut.Profile[0])
    baseline = state.get(MARKER)
    require(signature(body, operations, include_profile=False) == state.get(PROFILE_STATE)
            or signature(body, operations) == baseline or signature(body, operations, include_depth=True) == baseline,
            "Native composed-body Save As supports only the original size, bore, Pad, translation and Scale drives")
    source = read_source(source)
    require(sha256(source).hexdigest() == state.get(SOURCE), "The native composed body source changed since Open")
    translation = tuple(value / 1000. for value in move.Translation)
    target.write_bytes(rewrite(source, xt, translation, scale.Factor, pad.Length.Value / 1000., profile))
    native = part.reference_shape(part.exact_bodies(str(target), use_bridge=False))
    require(matches_body_set(body.Shape, native, 3 if move.KeepOriginal else 2),
            "The saved native result differs from the FreeCAD solid roles")
