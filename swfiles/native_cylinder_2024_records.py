# SPDX-License-Identifier: LGPL-2.1-or-later
"""Native sketch, feature, and geometry records for a stock 2024 blind cylinder."""

from dataclasses import dataclass
from hashlib import sha256
from math import hypot, isfinite
import re
from struct import iter_unpack, pack, pack_into, unpack_from
from xml.etree.ElementTree import fromstring

from . import native_archive_cache
from .native_body_position import (
    CONFIG, HEADER, HISTORY, KEYWORDS, LIGHTWEIGHT, PARTITION, codecs, near, require, write_bounds,
)
from .native_counterbore_pmi import PMI, caption_offset
from .native_patterned_cut_radius_rollback import HEADER as DELTA_HEADER, frame, frames
from .native_straight_weldment_save import set_words
from .sldtree.archive import read_classes, read_names, read_scalars
from .sldtree.operations import _end_spec_header
from .sldtree.raw_array_sketches import _point, _record_heads, _segment, _tables
from .sw2fc import xt


_DELTA_TAIL_SIZE = 372
_DELTA_TAIL_LINKS = (228, 232, 261, 263, 265)
_DELTA_TAIL_MODE = 286
_DELTA_STATIC_TAIL = "074bd02a8ad61266b46392f8b8a5f9025e16bd01e311fb9cb82aab878688bd4a"
_SKETCH_CLASS = "moProfileFeature_c"
_PAD_CLASS = "moExtrusion_c"
_DRIVER_OFFSETS = (0, 948, 1182, 1206), (0, 930, 1164, 1188)
_LENGTH_UNITS = {0: .001, 2: 1., 3: .0254}  # millimeters, meters, decimal inches
_PLANES = {
    "Front Plane": (1, 0, 0, 0, 1, 0, 0, 0, 1),
    "Top Plane": (1, 0, 0, 0, 0, -1, 0, 1, 0),
    "Right Plane": (0, 0, -1, 0, 1, 0, 1, 0, 0),
}


@dataclass(frozen=True)
class ExtrusionFields:
    # Offsets relative to the owning D1 scalar, grouped by value and sign.
    positive_depth: tuple[int, ...]
    negative_depth: tuple[int, ...]
    positive_radius: tuple[int, ...]
    negative_radius: tuple[int, ...]
    # Copies of the solid center relative to the sketch owner.
    center: tuple[int, int]


_EXTRUSIONS = {
    ("Front Plane", False): ExtrusionFields((0, 71, 559, 583), (397, 421), (31, 55), (228,), (-1550, -980)),
    ("Front Plane", True): ExtrusionFields((0, 397, 421, 559, 583), (71,), (31, 55), (228,), (-1550, -980)),
    ("Top Plane", False): ExtrusionFields((0, 63, 325, 349, 487, 511), (), (31, 55), (156,), (-2124, -988)),
    ("Top Plane", True): ExtrusionFields((0, 559, 583), (63, 397, 421), (31, 55, 228), (), (-2124, -988)),
    ("Right Plane", False): ExtrusionFields((0, 55, 389, 413, 559, 583), (), (), (47, 71, 236), (-2132, -1566)),
    ("Right Plane", True): ExtrusionFields((0, 559, 583), (55, 389, 413), (), (47, 71, 236), (-2132, -1566)),
}
_SECONDARY_AXES = {"Front Plane": (0, -1, 0), "Top Plane": (1, 0, 0), "Right Plane": (1, 0, 0)}
# Native Top Plane reversals serialize a local 180-degree rotation before the radius cache.
_TOP_REVERSED_FRAME = (-1., 0., 0., 0., 1., 0., -0., 0., -1.)


@dataclass(frozen=True)
class Cylinder:
    labels: tuple[str, str]
    radius: float
    depth: float
    diameter: bool
    plane: str
    reversed: bool

    @property
    def rotation(self):
        return _PLANES[self.plane]

    @property
    def direction(self):
        return tuple(-v if self.reversed else v for v in self.rotation[6:])


def tree_cylinder(tree):
    features = [item for item in tree["features"] if item.get("kind") != "plane"]
    if len(features) != 2 or tree.get("errors"):
        return None
    sketch, pad = features
    parents = sketch.get("parents", ())
    if (sketch.get("type") != "ProfileFeature" or pad.get("type") != "Extrusion"
            or any(item.get("suppressed") for item in features) or len(parents) != 1
            or pad.get("parents") != [sketch["name"]] or sketch["name"] == pad["name"]
            or pad.get("end") != "blind" or pad.get("operation") != "join"
            or pad.get("start") not in (None, 0)
            or any(pad.get(k) for k in ("both_directions", "draft", "thin", "second_end"))):
        return None
    plane, = parents
    backwards = bool(pad.get("reverse"))
    profile = sketch.get("sketch", {})
    transform = profile.get("to_model", {})
    if ((plane, backwards) not in _EXTRUSIONS or tuple(transform.get("rotation", ())) != _PLANES[plane]
            or transform.get("origin") != [0, 0, 0] or transform.get("scale") != 1):
        return None
    segments = profile.get("segments", ())
    dimensions = profile.get("dimensions", ())
    pad_dimensions = pad.get("dimensions", ())
    if len(segments) != 1 or len(dimensions) != 1 or len(pad_dimensions) != 1 or profile.get("relations"):
        return None
    segment, = segments
    driver, = dimensions
    pad_driver, = pad_dimensions
    if (segment.get("kind") != "arc" or not segment.get("full_circle") or segment.get("construction")
            or segment.get("center") != [0, 0, 0] or driver.get("driving") is False
            or driver.get("name") != "D1@" + sketch["name"] or pad_driver.get("name") != "D1@" + pad["name"]):
        return None
    radius, depth = segment["radius"] / 1000, pad["depth"] / 1000
    diameter = driver["text"].startswith("<MOD-DIAM>")
    if not (diameter or driver["text"].startswith("R")):
        return None
    if not (supported_sizes(radius, depth) and near(radius * (2 if diameter else 1), driver["system_value"])
            and near(depth, pad_driver["system_value"])):
        return None
    return Cylinder((sketch["name"], pad["name"]), radius, depth, diameter, plane, backwards)


def supported_sizes(radius, depth):
    return all(isfinite(amount) and .001 <= amount <= .1 for amount in (radius, depth))


def _expanded(archive, name):
    return archive.streams[name].expanded


def _history_fields(history, labels, roles, source, radius, depth):
    sketch, pad = roles
    class_rows = {(offset + 6 + len(name), name) for offset, name in read_classes(history)}
    require({(sketch.offset, _SKETCH_CLASS), (pad.offset, _PAD_CLASS)} <= class_rows,
            "The sketch or extrusion owner does not match the native class.")
    rows = read_scalars(history, labels, sw_version=17000)
    require(len(rows) == 2 and sketch.offset < rows[0].offset < pad.offset < rows[1].offset,
            "Expected exactly two feature-owned native driving dimensions.")
    radial, linear = rows
    require(radial.radial_driving is not False and b"sgCircleDim" in history[sketch.offset:radial.offset]
            and b"moDisplayRadialDim_c" in history[radial.offset:pad.offset]
            and history.count(b"moDisplayRadialDim_c") == 1,
            "The source circle dimension framing is unsupported.")

    tables = [(records, points) for offset, records, points in _tables(history, _record_heads(history))
              if sketch.offset < offset < pad.offset]
    require(len(tables) == 2 and [flag for _, flag in tables] == [True, False]
            and [len(records) for records, _ in tables] == [2, 1],
            "Expected one native circle and its two point records.")
    (point_records, _), ((curve_record,), _) = tables
    roster = [_point(history, offset) for offset in point_records]
    circle = _segment(history, curve_record, roster)
    require(circle is not None and circle.get("full_circle") and not circle.get("construction")
            and circle["center"] == [0, 0, 0] and near(circle["radius"] / 1000, source.radius),
            "The typed sketch point roster does not match the original circle.")
    start_index, = unpack_from("<H", history, curve_record + 64)
    position = point_records[start_index] + 66
    x, y = unpack_from("<2d", history, position)

    old_radius, old_depth = source.radius, source.depth
    factor = 2 if source.diameter else 1
    fields = [
        (radial.offset + offset, factor * old_radius, factor * radius)
        for offset in _DRIVER_OFFSETS[0 if source.diameter else 1]
    ]
    layout = _EXTRUSIONS[source.plane, source.reversed]
    fields.extend((linear.offset + offset, old_depth, depth) for offset in layout.positive_depth)
    fields.extend((linear.offset + offset, -old_depth, -depth) for offset in layout.negative_depth)
    fields.extend((linear.offset + offset, old_radius, radius) for offset in layout.positive_radius)
    fields.extend((linear.offset + offset, -old_radius, -radius) for offset in layout.negative_radius)
    half = -.5 if source.reversed else .5
    fields.extend((sketch.offset + offset, old_depth * half, depth * half) for offset in layout.center)
    fields.extend(((position, x, x * (radius / old_radius)),
                   (position + 8, y, y * (radius / old_radius))))
    return set_words(history, fields)


def _reverse_history(history, names, roles, source, radius, depth):
    """Flip the owned end specification and directional copies after setting the lengths."""
    sketch, pad = roles
    _, d1 = read_scalars(history, names, sw_version=17000)
    specs = [at + 6 + len(name) - 2 for at, name in read_classes(history)
             if name == "moEndSpec_c" and pad.offset < at < d1.offset]
    require(len(specs) == 1 and _end_spec_header(history, specs[0], 0) == (1, source.reversed, 0),
            "The original blind extrusion direction could not be verified.")
    sense = -1 if source.reversed else 1
    current = _EXTRUSIONS[source.plane, source.reversed]
    target = _EXTRUSIONS[source.plane, not source.reversed]
    fields = [(sketch.offset + at, sense * depth / 2, -sense * depth / 2) for at in current.center]
    shift = 72 if source.plane == "Top Plane" and source.reversed else 0
    secondary = 415 + shift if source.plane == "Top Plane" else 479
    for at, direction in ((105, source.rotation[6:]), (secondary, _SECONDARY_AXES[source.plane])):
        for index, value in enumerate(direction):
            fields.append((d1.offset + at + 8 * index, sense * value, -sense * value))
    if source.plane == "Top Plane":
        for at in (63, 325 + shift, 349 + shift):
            fields.append((d1.offset + at, sense * depth, -sense * depth))
        fields.extend(((d1.offset + 156 + shift, -sense * radius, sense * radius),
                       (d1.offset + 213 + shift, -sense, sense)))
        annotation, = unpack_from("<d", history, d1.offset + 245 + shift)
        require(isfinite(annotation), "Invalid Top Plane extrusion annotation position.")
        fields.append((d1.offset + 245 + shift, annotation, -annotation))
    else:
        fields.extend((d1.offset + at, depth, -depth)
                      for at in current.positive_depth if at in target.negative_depth)
        fields.extend((d1.offset + at, -depth, depth)
                      for at in current.negative_depth if at in target.positive_depth)
    revised = bytearray(set_words(history, fields))
    pack_into("<I", revised, specs[0] + 12, int(not source.reversed))
    if source.plane == "Top Plane":
        frame_at = d1.offset + 156
        require(history[frame_at - 3:frame_at] == b"\x01\x00" + bytes((source.reversed,)),
                "Unexpected Top Plane extrusion frame flag.")
        if source.reversed:
            require(unpack_from("<9d", history, frame_at) == _TOP_REVERSED_FRAME,
                    "Unexpected reversed Top Plane extrusion frame.")
            del revised[frame_at:frame_at + 72]
        else:
            revised[frame_at:frame_at] = pack("<9d", *_TOP_REVERSED_FRAME)
        revised[frame_at - 1] = int(not source.reversed)
    return bytes(revised)


def _length_format(config, classes):
    units, = [offset for offset, name in classes if name == "moUnitsTable_c"]
    length, = [offset for offset, name in classes if name == "moLengthUserUnits_c"]
    require((units + 22 == length and (length + 157, "moAngleUserUnits_c") in classes),
            "Unexpected native length-unit record framing.")
    value = length + 6 + len("moLengthUserUnits_c")
    places, = unpack_from("<I", config, value)
    unit, = unpack_from("<H", config, value + 62)
    require(places <= 8 and unit in _LENGTH_UNITS, "The native cylinder's decimal length format is unsupported.")
    return _LENGTH_UNITS[unit], places


def _annotations(keywords, pmi, roles, source, radius, depth, length_format):
    xml_at = keywords.find(b"<?xml ")
    require(xml_at in (0, 1), "The source keyword index framing is unsupported.")
    root = fromstring(keywords[xml_at:])
    require([(node.get("id"), node.get("Name")) for node in root.findall("Configuration")] == [("0", "Default")],
            "The source must have one Default configuration.")
    diameter = source.diameter
    prefix = b"&lt;MOD-DIAM&gt;" if diameter else b"R"
    fmt = b"<MOD-DIAM><DIM>" if diameter else b"R<DIM>"
    subtype = b"Diameter" if diameter else b"Radial"
    factor = 2 if diameter else 1
    unit, places = length_format
    tolerance = .5 * 10 ** -places + 1e-10
    pmi = bytearray(pmi)
    for index, (tag, owner, label, display, semantic, kind, before, after) in enumerate(zip(
            (b"Sketch", b"Extrusion"), roles, source.labels, (prefix, b""), (fmt, b"<DIM>"),
            (subtype, b"Linear"), (factor * source.radius, source.depth), (factor * radius, depth), strict=True)):
        require(owner.object_id is not None, "Missing native feature identity.")
        element, = [n for n in root.findall(tag.decode()) if n.get("id") == str(owner.object_id)
                    and n.get("Name") == label]
        require([dim.get("Name") for dim in element.findall("Dimension")] == ["D1"],
                "Unexpected native keyword dimension roster.")
        anchor = re.compile(rb'<%s id="%d" Name="[^"]*"[^>]*><Dimension Name="D1">%s([0-9]+(?:\.[0-9]+)?)</Dimension></%s>'
                            % (tag, owner.object_id, re.escape(display), tag))
        matches = list(anchor.finditer(keywords))
        require(len(matches) == 1 and len(matches[0][1].partition(b".")[2]) <= places
                and abs(float(matches[0][1]) - before / unit) <= tolerance,
                "The native D1 keyword disagrees with its stored decimal length format.")
        if not near(before, after):
            begin, end = matches[0].span(1)
            text = f"{after / unit:.{places}f}"
            if places:
                text = text.rstrip("0").rstrip(".")
            keywords = keywords[:begin] + text.encode("ascii") + keywords[end:]
        offset = caption_offset(pmi, b"D1@" + label.encode("utf-8"), semantic, kind,
                                dimension_type=index, object_id=10 if index == 0 else 0)
        require(near(unpack_from(">d", pmi, offset)[0], before), "The original native PMI dimension disagrees.")
        if not near(before, after):
            pack_into(">d", pmi, offset, after)
    return keywords, bytes(pmi)


def _envelope(radius, depth, direction=(0, 0, 1)):
    middle = [component * depth / 2 for component in direction]
    maximum = [max(0., component * depth) if component else radius for component in direction]
    minimum = [min(0., component * depth) if component else -radius for component in direction]
    return (*middle, *maximum, *minimum, hypot(radius, radius, depth / 2))


def _validate_rollback(delta, graph, solid):
    """Check the delta's typed references against the primary solid and retain the original frame."""
    header_end = len(DELTA_HEADER) + 55
    tail_start = len(delta) - _DELTA_TAIL_SIZE
    require(delta.startswith(DELTA_HEADER) and tail_start > header_end and (tail_start - header_end) % 4 == 0,
            "Unexpected native cylinder rollback framing.")
    head = delta[len(DELTA_HEADER):header_end]
    first, second, sequence = unpack_from(">HHI", head, 9)
    second_copy, third = unpack_from(">HH", head, 20)
    count, = unpack_from(">I", head, 30)
    phase = head[45]
    sequence_copy, = unpack_from(">I", head, 47)
    node_types = {node.identity.target + 1: node.kind for node in graph.nodes.values()}
    require(head[:9] == bytes.fromhex("00e7000000000003ff") and head[17:20] == b"\x00\x04\xff"
            and head[24:30] == bytes.fromhex("000100010001") and head[34:45] == bytes(11)
            and head[46] == 0 and head[51:] == bytes.fromhex("00010001")
            and first == max(node_types) + 1 and second == second_copy == first + 1 and third == second + 1
            and sequence == sequence_copy > 0 and phase in (1, 3),
            "The cylinder rollback header disagrees with the primary solid.")
    rows = list(iter_unpack(">HH", delta[header_end:tail_start]))
    identities = {identity for identity, _ in rows}
    boundary_ids = {item.identity.target + 1 for item in (
        solid.lower_circle, solid.upper_circle, solid.upper_plane, solid.wall,
    )}
    require(len(rows) == len(identities) <= count <= len(node_types) and boundary_ids <= identities
            and all(node_types.get(identity) == kind for identity, kind in rows),
            "The cylinder rollback references disagree with the primary solid.")
    tail = bytearray(delta[tail_start:])
    expected = (third + 1, third, third, third + 1, second)
    require(tuple(unpack_from(">H", tail, at)[0] for at in _DELTA_TAIL_LINKS) == expected
            and tail[_DELTA_TAIL_MODE] == (2 if phase == 3 else 3), "Unexpected native cylinder rollback links.")
    # The remaining trailer is opaque. Accept the observed body only after validating its variable fields.
    for at in _DELTA_TAIL_LINKS:
        pack_into(">H", tail, at, 0)
    tail[_DELTA_TAIL_MODE] = 0
    require(sha256(tail).hexdigest() == _DELTA_STATIC_TAIL, "Unexpected native cylinder rollback trailer.")


def resized_partition(partition, source, radius, depth, *, reverse_direction=False):
    _, graph = codecs()
    contents = frames(partition, variable=True)
    require(len(contents) == 2, "Expected one native cylinder rollback frame.")
    _, stop, raw = contents[0]
    decoded = graph["decode"](xt, raw)
    direction = source.direction
    solid = graph["cylinder_roles"](decoded, direction=direction)
    _validate_rollback(contents[1][2], decoded, solid)
    before = solid.radius, solid.depth
    require(all(near(a, b) for a, b in zip(before, (source.radius, source.depth), strict=True)),
            "The saved solid does not agree with the driving radius and depth.")
    resized = graph["resize_cylinder"](xt, raw, radius, depth, expected_before=before, direction=direction,
                                       reversed_output=reverse_direction)
    return frame(resized) + partition[stop:]


def replacements(archive, source, radius, depth, *, reverse_direction=False):
    require(supported_sizes(radius, depth), "The qualified radius and pad depth are each 1 to 100 mm.")
    require("_MO_VERSION_17000/History" in archive.streams
            and len([name for name in archive.streams if name.startswith("Contents/Config-")
                     and name.removeprefix("Contents/Config-").isdigit()]) == 1,
            "The source archive is outside the measured single-configuration SOLIDWORKS 2024 layout.")
    history = _expanded(archive, HISTORY)
    names = read_names(history)
    roles = tuple(next((row for row in names if row.value == label and row.object_id is not None), None)
                  for label in source.labels)
    require(None not in roles and roles[0].offset < roles[1].offset, "Missing original sketch or Pad owner.")
    partition = resized_partition(_expanded(archive, PARTITION), source, radius, depth,
                                  reverse_direction=reverse_direction)
    direction = source.direction
    config = _expanded(archive, CONFIG)
    config_classes = read_classes(config)
    display = _length_format(config, config_classes)
    indexed, pmi = _annotations(_expanded(archive, KEYWORDS), _expanded(archive, PMI), roles,
                                source, radius, depth, display)
    header = _expanded(archive, HEADER)
    require(header == _expanded(archive, "Header2"), "The native model header copies differ.")
    box = _envelope(source.radius, source.depth, direction=direction)
    new_direction = tuple(-component for component in direction) if reverse_direction else direction
    new_box = _envelope(radius, depth, direction=new_direction)
    updated_header = write_bounds(header, (len(header) - 160,), box, new_box)
    history = _history_fields(history, names, roles, source, radius, depth)
    if reverse_direction:
        history = _reverse_history(history, names, roles, source, radius, depth)
    return {
        HISTORY: history,
        PARTITION: partition,
        KEYWORDS: indexed,
        PMI: pmi,
        HEADER: updated_header,
        "Header2": updated_header,
        CONFIG: write_bounds(config, (at + 52 for at, name in config_classes if name == "moTransRefPlaneData_c"),
                             box, new_box),
        LIGHTWEIGHT: write_bounds(_expanded(archive, LIGHTWEIGHT), (4,), box, new_box),
    }


def rewrite(archive, source, radius, depth, *, reverse_direction=False):
    codec, _ = codecs()
    changes = replacements(archive, source, radius, depth, reverse_direction=reverse_direction)
    if not reverse_direction and near(source.radius, radius) and near(source.depth, depth):
        return archive.data
    revised = codec["rewrite_archive"](archive, changes, relocate=True)
    return native_archive_cache.omit_display(codec, codec["parse_archive"](revised))
