# SPDX-License-Identifier: LGPL-2.1-or-later
"""Edit the measured embedded circular emboss history in a formed recipient."""

from functools import lru_cache
from math import isclose, isfinite, sqrt
from pathlib import Path
from runpy import run_path
from struct import pack, pack_into, unpack_from
from zlib import compress, decompressobj

from .sldtree.archive import read_classes, read_names, read_scalars


TOOL = "moFormTool_c"
INSTANCE = "moFormToolInstance_c"
FLAT = "moTemplateFlatPattern_c"
STEEL = bytes.fromhex("fffeff05") + "Steel".encode("utf-16le")
SINGLE_DEPTH = ((0, 1), (63, -1), (389, 1), (413, 1), (559, 1), (583, 1), (591, 1))
INNER_TIP = ((2637, 1), (2661, 1), (2786, -1), (3599, -1), (3623, -1))
STOP_RADIUS = (6371, 6395, 6512, 7325, 7349)
STOP_LAST_OFFSETS = (19285, 19283)
STOP_LAST_PREFIX = bytes.fromhex("0000000000000000f03f00000000000000001e00")
STOP_LAST_SUFFIX = bytes.fromhex("00000000000000000200020000000000")
EMBEDDED_MEASUREMENTS = (
    ("Boss-Extrude1", 26, "Emboss Depth", 22),
    ("Sketch3", 19, "Diameter", 21),
    ("Fillet", 28, "Inside Fillet Radius", 27),
    ("Fillet2", 37, "Outside Fillet Radius", 36),
)
JOURNAL_PATCHES = (
    ((8, 31, "radius", "stop"),),
    ((6, 54, "major_radius", "stop"), (7, 31, "centre", "upper_join_z"),
     (7, 31, "radius", "upper_join_radius"), (18, 31, "centre", "upper_plane"),
     (29, 31, "radius", "stop"), (43, 50, "pvec", "upper_plane"),
     (17, 54, "centre", "inner_tip")),
    ((7, 51, "radius", "stop"), (8, 31, "radius", "stop"), (23, 31, "radius", "stop"),
     (28, 31, "centre", "upper_join_z"), (28, 31, "radius", "upper_join_radius"),
     (29, 31, "centre", "lower_join_z"), (29, 31, "radius", "lower_join_radius"),
     (19, 31, "centre", "lower_plane"), (43, 54, "centre", "inner_tip"),
     (30, 31, "centre", "upper_plane"), (69, 50, "pvec", "upper_plane"),
     (75, 54, "centre", "inner_tip"), (60, 54, "major_radius", "stop"),
     (52, 54, "major_radius", "stop"), (17, 50, "pvec", "lower_plane")),
)


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def near(left, right):
    return isclose(left, right, abs_tol=1e-14, rel_tol=0)


def one(items, name):
    values = tuple(items)
    require(len(values) == 1, f"Expected one embedded forming-tool {name}")
    return values[0]


@lru_cache(maxsize=1)
def _graph_codec():
    path = Path(__file__).with_name("native_trial") / "parasolid-13006-graph.py"
    return run_path(str(path))


def dimension_records(payload):
    classes = read_classes(payload)
    names = read_names(payload)
    scalars = read_scalars(payload, names)
    outer = one((at for at, kind in classes if kind == INSTANCE), INSTANCE)
    tool = one((at for at, kind in classes if kind == TOOL), TOOL)
    flat = one((at for at, kind in classes if kind == FLAT), FLAT)
    require(outer < tool < flat, "Embedded forming-tool history is not inside its native instance")
    owner = one((row for row in names if row.offset == outer + 6 + len(INSTANCE)), "instance name")
    require(owner.object_id == 52, "The native forming instance has an unexpected ID")
    protected = [row for row in names if tool < row.offset < flat]
    values = []
    for feature_name, feature_id, scalar_name, scalar_id in EMBEDDED_MEASUREMENTS:
        feature = one((row for row in protected if row.value == feature_name and row.object_id == feature_id),
                      f"{feature_name} owner")
        end = next((row.offset for row in protected if row.offset > feature.offset and row.object_id is not None), flat)
        label = one((row for row in protected if feature.offset < row.offset < end and row.value == scalar_name), scalar_name)
        scalar = one((row for row in scalars if row.name_offset == label.offset and row.object_id == scalar_id), scalar_name)
        values.append(scalar)
    depth, width, inner, outer_radius = values
    require(all(near(row.value, wanted) for row, wanted in zip(
        (width, inner, outer_radius), (.05, .003, .005), strict=True
    )), "Embedded tool geometry has unsupported dimensions")
    return tool, flat, depth


def measures(depth):
    tip = .003 - depth
    stop = .022 + sqrt(.008**2 - (.005 + tip)**2)
    upper, lower = .625, .375
    return {
        "depth": depth, "upper_plane": -depth, "lower_plane": -depth - .002,
        "inner_tip": tip, "stop": stop,
        "upper_join_z": -.005 + (.005 + tip) * upper,
        "upper_join_radius": stop + (.022 - stop) * upper,
        "lower_join_z": -.005 + (.005 + tip) * lower,
        "lower_join_radius": stop + (.022 - stop) * lower,
    }


def measured_bounds(payload, begin, end, before):
    depth, stop = before["depth"], before["stop"]
    expected = (0., -depth/2, 0., stop, 0., stop, -stop, -depth, -stop,
                sqrt(2*stop*stop + (depth/2)**2))
    if end - begin < 80:
        raise ValueError("Missing embedded forming-tool bounds")
    matches = []
    bbox_tag = pack("<d", -depth)
    pos = payload.find(bbox_tag, begin + 56, end - 23)
    while pos >= 0:
        at = pos - 56
        if all(near(actual, value) for actual, value in zip(unpack_from("<10d", payload, at), expected, strict=True)):
            matches.append(at)
        pos = payload.find(bbox_tag, pos + 1, end - 23)
    require(len(matches) == 2, "Expected the two measured embedded forming-tool bounds")
    distance = matches[1] - matches[0]
    material = matches[0] + 258
    require(distance in (2093, 2109)
            or (distance == 2119 and payload[material:material + 2 * len(STEEL)] == STEEL * 2),
            "The measured embedded forming-tool bounds have unrecognized intermediary records")
    return matches


def update_bounds(data, offset, after):
    depth, stop = after["depth"], after["stop"]
    for index, value in (
        (1, -depth / 2), (3, stop), (5, stop), (6, -stop), (7, -depth), (8, -stop),
        (9, sqrt(2*stop*stop + (depth/2)**2)),
    ):
        pack_into("<d", data, offset + 8 * index, value)


def history_words(data, depth_at, before, after):
    for offsets, key in ((SINGLE_DEPTH, "depth"), (INNER_TIP, "inner_tip"),
                         (tuple((offset, 1) for offset in STOP_RADIUS), "stop")):
        for offset, sign in offsets:
            at = depth_at + offset
            require(near(unpack_from("<d", data, at)[0], sign * before[key]),
                    f"The embedded forming-tool {key} disagrees at relative offset {offset}")
            pack_into("<d", data, at, sign * after[key])
    # Save3 can move this one copy by two bytes. Bind both measured positions
    # to the same narrow record instead of searching for approximate doubles.
    matches = []
    for relative in STOP_LAST_OFFSETS:
        at = depth_at + relative
        if (data[at-len(STOP_LAST_PREFIX):at] == STOP_LAST_PREFIX
                and data[at+8:at+8+len(STOP_LAST_SUFFIX)] == STOP_LAST_SUFFIX
                and near(unpack_from("<d", data, at)[0], before["stop"])):
            matches.append(at)
    offset = one(matches, "terminal stop-radius record")
    pack_into("<d", data, offset, after["stop"])


def frames(payload, begin, end, guid):
    found = []
    pos = payload.find(guid, begin + 4, end)
    while pos >= 0:
        start = pos - 4
        count, = unpack_from("<I", payload, start)
        raw_size, packed_size = unpack_from("<II", payload, start + 20)
        finish = start + 4 + count
        require(0 < raw_size < 6000 and count == 32 + packed_size
                and finish <= end and payload[finish - 8:finish] == bytes(8)
                and payload[start - 1] == 0 and unpack_from("<I", payload, start - 5)[0] == count + 5,
                "Unexpected embedded forming-tool frame envelope")
        dec = decompressobj()
        raw = dec.decompress(payload[start + 28:finish - 8], raw_size + 1)
        require(dec.eof and not dec.unused_data and len(raw) == raw_size,
                "Incomplete embedded forming-tool geometric frame")
        found.append((start, finish, raw))
        pos = payload.find(guid, finish + 4, end)
    require(len(found) == 5, "Expected all five measured forming-tool frames")
    return found


def rewrite_graph(raw, patches, before, after, xt, graph_codec, count, face_count):
    graph = graph_codec["decode"](xt, raw)
    require(graph.encode(xt) == raw and len(graph.nodes) == count
            and sum(node.kind == 14 for node in graph.nodes.values()) == face_count,
            "Unsupported forming-tool snapshot topology")
    for node_id, node_kind, field, role in patches:
        node = graph.nodes.get(node_id)
        require(node is not None and node.kind == node_kind,
                "The embedded forming-tool analytic owner changed")
        value = graph.value(node, field)
        old, new = (shape[role] for shape in (before, after))
        if field in ("centre", "pvec"):
            require(value[:2] == [0., 0.] and near(value[2], old),
                    f"The embedded {role} axis changed at node {node_id}")
            new = [value[0], value[1], new]
        else:
            require(near(value, old), f"The embedded {role} radius changed at node {node_id}")
        graph.set_value(node, field, new)
    updated = graph.encode(xt)
    require(graph_codec["decode"](xt, updated).nodes == graph.nodes,
            "The embedded analytic graph did not round trip")
    return updated


def packet(raw, guid):
    # The two native same-layout recipients use zlib level 1 in all five embedded frames.
    packed = compress(raw, 1)
    return pack("<I", len(packed) + 32) + guid + pack("<II", len(raw), len(packed)) + packed + bytes(8)


def rewrite_form_history(payload: bytes, before_mm: float, after_mm: float, *, xt=None, graph_codec=None) -> bytes:
    """Edit only the embedded die history, preserving the outer instance's bytes."""
    require(all(isfinite(value) and 4.75 <= value <= 5.375 for value in (before_mm, after_mm)),
            "Use a measured circular emboss depth between 4.75 and 5.375 mm")
    if xt is None:
        from .sw2fc import xt
    graph_codec = _graph_codec() if graph_codec is None else graph_codec
    tool_start, flat, depth = dimension_records(payload)
    require(near(depth.value, before_mm / 1000), "The original embedded Emboss Depth changed")
    before, after = (measures(mm / 1000) for mm in (before_mm, after_mm))
    guid = graph_codec["ZLB_GUID"]
    embedded = frames(payload, tool_start, flat, guid)
    require(depth.offset > embedded[0][1] and depth.offset + STOP_RADIUS[-1] < embedded[2][0],
            "The embedded tool depth and orientation fields are out of native order")
    require(tuple(len(raw) for _start, _finish, raw in embedded) == (2463, 2453, 1666, 3611, 4556),
            "The embedded forming tool has an unmeasured snapshot layout")
    data = bytearray(payload)
    for offset in measured_bounds(payload, tool_start, embedded[0][0], before):
        update_bounds(data, offset, after)
    history_words(data, depth.offset, before, after)
    replacements = []
    for (start, finish, raw), patches, (count, kind) in zip(
        embedded[2:], JOURNAL_PATCHES, ((32, 1), (84, 4), (102, 7)), strict=True
    ):
        changed = rewrite_graph(raw, patches, before, after, xt, graph_codec, count, kind)
        chunk = packet(changed, guid)
        replacements.append((start - 5, finish, pack("<I", len(chunk) + 1) + bytes(1) + chunk))
    if before_mm == after_mm:
        return payload
    for start, finish, chunk in reversed(replacements):
        data[start:finish] = chunk
    result = bytes(data)
    new_tool, new_flat, new_depth = dimension_records(result)
    require(new_tool == tool_start and near(new_depth.value, after_mm / 1000)
            and result[:new_tool] == payload[:tool_start] and result[new_flat:] == payload[flat:],
            "The forming-tool edit escaped the embedded owner")
    frames(result, new_tool, new_flat, guid)
    return result
