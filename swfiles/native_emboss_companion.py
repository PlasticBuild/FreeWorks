# SPDX-License-Identifier: LGPL-2.1-or-later
"""Source-only edits on measured circular emboss companion and native return layouts."""

from dataclasses import replace
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
from math import isclose, sqrt
from struct import pack_into, unpack_from

from .native_supporting_formats import emboss_writer
from .sldtree.archive import read_classes, read_names, read_scalars
from .sw2fc import xt as default_xt


RETURN_STREAMS = "a396d7f7e899fdf928063ec4c2e2649fc743800d5b2b292c23a7a0f611257c46"
RETURN_TOPOLOGY = "4de503d50c6dcfb8a92c97cef8b08af54f8c25cc761c1906278a7d9e92d271b7"
STATE_FIELDS = frozenset({"highest_id", "current_id"})
ARCHIVE = emboss_writer.ARCHIVE
CONFIG, HEADER, HISTORY, LIGHTWEIGHT, PARTITION, KEYWORDS = (
    emboss_writer.CONFIG, emboss_writer.HEADER, emboss_writer.HISTORY,
    emboss_writer.LIGHTWEIGHT, emboss_writer.PARTITION, emboss_writer.KEYWORDS,
)
INDEX = b'<Dimension Name="Emboss Depth">'


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def one(items, role):
    result = tuple(items)
    require(len(result) == 1, f"Expected one typed {role}")
    return result[0]


def _streams(archive):
    return {name: entry.expanded for name, entry in archive.streams.items()}


def _indexed(depth_mm):
    display = Decimal(str(depth_mm)).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
    return format(display, "f").rstrip("0").rstrip(".").encode("ascii")


def _history_state(history):
    names = read_names(history)
    scalars = read_scalars(history, names)
    classes = read_classes(history)
    boss_at = one((offset for offset, cls in classes if cls == "moBoss_c"), "Boss class")
    boss = one((entry for entry in names if entry.offset == boss_at + 6 + len("moBoss_c")
                and entry.object_id == 26 and entry.value == "Boss-Extrude1"), "Boss-Extrude1 owner")
    end = one((entry.offset for entry in names if entry.object_id == 43 and entry.value == "Orientation sketch"),
              "Orientation sketch owner")
    depth_name = one((entry for entry in names if boss.offset < entry.offset < end and entry.value == "Emboss Depth"),
                     "Boss depth name")
    depth = one((entry for entry in scalars if entry.name_offset == depth_name.offset and entry.object_id == 22),
                "Emboss Depth driving scalar")
    for label, identity, expected in (("Diameter", 21, .05), ("Inside Fillet Radius", 27, .003),
                                      ("Outside Fillet Radius", 36, .005)):
        name = one((item.offset for item in names if item.value == label), label)
        value = one((item.value for item in scalars if item.name_offset == name and item.object_id == identity), label)
        require(value == expected, f"The source {label} differs from the measured circular tool")
    return depth


def _primary_changes(before, after):
    tip, stop, join_y, join_r = emboss_writer.measures(before)
    next_tip, next_stop, next_y, next_r = emboss_writer.measures(after)
    return (
        (7, 54, "major_radius", stop, next_stop), (8, 31, "centre", [0, join_y, 0], [0, next_y, 0]),
        (8, 31, "radius", join_r, next_r), (50, 31, "centre", [0, -before, 0], [0, -after, 0]),
        (61, 31, "radius", stop, next_stop), (73, 50, "pvec", [0, -before, 0], [0, -after, 0]),
        (49, 54, "centre", [0, tip, 0], [0, next_tip, 0]),
    )


def _return_topology(primary, xt):
    graph = emboss_writer.GRAPH["decode"](xt, primary)
    require(graph.schema_name == "SCH_3501256_35102_13006" and len(graph.nodes) == 122 and graph.encode(xt) == primary,
            "Unexpected companion Parasolid roster")
    state = graph.nodes.get(1)
    require(state is not None and state.kind == 101, "The companion partition state is missing")
    highest = graph.value(state, "highest_id")
    current = graph.value(state, "current_id")
    require(isinstance(highest, int) and highest == current and highest >= 201,
            "Unexpected native companion partition state counters")
    dynamic = {(identity, field) for identity, _, field, *_ in _primary_changes(.00525, .00528125)}
    rows = []
    for identity, node in graph.nodes.items():
        opaque = node.kind in (82, 98)
        values = () if opaque else tuple((field[0], value) for field, value in zip(
            graph.schemas[node.kind].fields, node.values, strict=True
        ) if (identity, field[0]) not in dynamic and not (identity == 1 and field[0] in STATE_FIELDS))
        rows.append((identity, node.kind, node.identity, None if opaque else node.length, values))
    require(sha256(repr(rows).encode()).hexdigest() == RETURN_TOPOLOGY,
            "Native companion topology differs from the measured circular tool")


def _layout(data, archive, streams, xt):
    partition = streams[PARTITION]
    primary, end = emboss_writer.read_frame(partition, 0)
    history = streams[HISTORY]
    scalar = _history_state(history)
    if scalar.offset == 22069:
        family = replace(emboss_writer.RETURN, history_shift=97, header_size=3555)
        header = streams[HEADER]
        stamp = streams["_DL_VERSION_17000/DLUpdateStamp"]
        light = streams[LIGHTWEIGHT]
        revisions = streams["ModelStamps"]
        require(sha256("\0".join(sorted(streams)).encode()).hexdigest() == RETURN_STREAMS and
                header == streams["Header2"] and len(header) == 3555 and
                header.startswith(b"\xff\xff\x01\x00\x0a\x00moHeader_c") and len(light) == 1411 and
                len(stamp) == 6 and len(revisions) == 12 and light[:4] == stamp[:4] == revisions[4:8],
                "Unexpected returned circular-tool archive metadata")
        _return_topology(primary, xt)
        if end < len(partition):
            delta, final = emboss_writer.read_frame(partition, end)
            require(final == len(partition) and len(delta) == 15621 and b"TRANSMIT FILE (deltas)" in delta[:68],
                    "Unsupported rollback delta in the measured native return")
    else:
        family = emboss_writer.known_layout(data)
        require(family == emboss_writer.RETURN and end == len(partition)
                and emboss_writer.immutable_fingerprint(archive) in emboss_writer.GENERATED_FAMILIES,
                "Only the qualified companion families are supported")
    require(scalar.offset == 21972 + family.history_shift and .00475 <= scalar.value <= .005375,
            "The native depth operand is outside its measured layout")
    display = _indexed(round(scalar.value * 1000, 12))
    require(streams[KEYWORDS].count(INDEX + display + b"</Dimension>") == 1,
            "The indexed depth disagrees with the driving history")
    return replace(family, depth=scalar.value, display=display, history_size=len(history), primary_end=end), primary


def _rewrite_history(xt, payload, layout, after):
    if layout.history_shift == 31:
        return emboss_writer.write_history(xt, payload, layout, after)

    # The returned file has a wider journal field, and its second compressed support
    # is one byte shorter. Measure the pre-support and orientation scopes separately.
    before = layout.depth
    prefix, orientation = layout.history_shift, layout.history_shift - 1
    require(prefix == 97 and payload[21926 + prefix:21950 + prefix] == "Emboss Depth".encode("utf-16le") and
            payload[40460 + orientation:40496 + orientation] == "Orientation sketch".encode("utf-16le"),
            "Unmeasured depth or orientation owner framing in the native return")
    head = bytearray(payload)
    patch_double = emboss_writer.patch_double
    for at in (21972, 22361, 22385, 22531, 22555, 22563):
        patch_double(head, at + prefix, before, after)
    patch_double(head, 22035 + prefix, -before, -after)

    tip, stop, _, _ = emboss_writer.measures(before)
    new_tip, new_stop, _, _ = emboss_writer.measures(after)
    for at, sign in ((24648, 1), (24672, 1), (24797, -1), (25610, -1), (25634, -1)):
        patch_double(head, at + prefix, sign * tip, sign * new_tip)
    for at in (28400, 28424, 28541, 29354, 29378):
        patch_double(head, at + prefix, stop, new_stop)
    patch_double(head, 41161 + orientation, stop, new_stop)
    for offset in (40877, 41303, 43772, 43798):
        at = offset + orientation
        x, y = unpack_from("<2d", head, at)
        require(isclose(sqrt(x * x + y * y), stop, rel_tol=0, abs_tol=1e-14) and x > 0 and y > 0,
                "Returned orientation sketch phase disagrees with the measured rim")
        pack_into("<2d", head, at, x * new_stop / stop, y * new_stop / stop)

    start = 44440 + orientation
    raw, tail = emboss_writer.read_frame(payload, start)
    updated = emboss_writer.graph_update(xt, raw, ((7, 31, "radius", stop, new_stop),),
                                    expected_count=24, expected_faces=1)
    wrapper, = unpack_from("<I", head, start - 5)
    require(wrapper == tail - start + 1 and head[start - 1] == 0, "Unexpected returned sketch snapshot envelope")
    frame = emboss_writer.pack_frame(updated)
    pack_into("<I", head, start - 5, len(frame) + 1)
    return bytes(head[:start]) + frame + bytes(head[tail:])


def rewrite(data, depth_mm, xt=None):
    """Return source-only native bytes, validating each touched history and geometry field."""
    require(4.75 <= depth_mm <= 5.375, "Depth must be within the measured 4.75 to 5.375 mm range")
    xt = default_xt if xt is None else xt
    archive = ARCHIVE["parse_archive"](data)
    source = _streams(archive)
    layout, primary = _layout(data, archive, source, xt)
    before, after = layout.depth, depth_mm / 1000
    authored = emboss_writer.graph_update(xt, primary, _primary_changes(before, after), expected_count=122, expected_faces=4)
    history = _rewrite_history(xt, source[HISTORY], layout, after)
    require(_history_state(history).value == after, "The new tool depth failed history readback")
    old_header = source[HEADER]
    require(old_header == source["Header2"] and len(old_header) == layout.header_size,
            "Expected identical measured tool headers")
    header = emboss_writer.write_bounds(old_header, len(old_header) - 160, before, after)
    pending = {
        PARTITION: emboss_writer.pack_frame(authored), HISTORY: history, HEADER: header, "Header2": header,
        CONFIG: emboss_writer.write_bounds(source[CONFIG], layout.config_bounds, before, after),
        LIGHTWEIGHT: emboss_writer.write_bounds(source[LIGHTWEIGHT], 4, before, after),
        KEYWORDS: source[KEYWORDS].replace(INDEX + layout.display + b"</Dimension>",
                                          INDEX + _indexed(depth_mm) + b"</Dimension>", 1),
    }
    if before == after:
        return data, ()
    edited = {name: payload for name, payload in pending.items() if payload != source[name]}
    result = ARCHIVE["rewrite_archive"](archive, edited, relocate=True)
    readback = ARCHIVE["parse_archive"](result)
    updated = _streams(readback)
    require(updated == source | edited, "Native companion changed incidental archive streams")
    measured, replay = _layout(result, readback, updated, xt)
    require(measured.depth == after and replay == authored, "Native companion failed typed round-trip validation")
    for name in source.keys() - edited.keys():
        before_member = archive.streams[name]
        after_member = readback.streams[name]
        require(data[before_member.payload:before_member.end] == result[after_member.payload:after_member.end],
                f"Native companion changed the packed {name} stream")
    return result, tuple(sorted(edited))

def read_depth_mm(data):
    """Read the driving emboss depth for either supported native companion family."""
    archive = ARCHIVE["parse_archive"](data)
    layout, primary = _layout(data, archive, _streams(archive), default_xt)
    before = layout.depth
    emboss_writer.graph_update(default_xt, primary, _primary_changes(before, before),
                              expected_count=122, expected_faces=4)
    return before * 1000
