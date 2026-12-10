# SPDX-License-Identifier: LGPL-2.1-or-later
"""Edit dimensions and boolean selections in measured native Combine parts."""

from collections import Counter
from dataclasses import dataclass
from functools import partial
from hashlib import sha256
import json
from math import hypot, isfinite
from pathlib import Path
import re
from struct import error as StructError, pack_into, unpack_from
from zipfile import ZipFile

from .native_archive_cache import DISPLAY, omit_display
from .native_body_position import CONFIG, HEADER, HISTORY, KEYWORDS, LIGHTWEIGHT, PARTITION
from .native_body_position import codecs, near, require, write_bounds
from .native_counterbore_pmi import PMI, caption_offset
from .native_patterned_cut_radius_rollback import frame, frames
from .native_straight_weldment_save import set_words
from .part_save_version import read_format
from .sldtree.archive import read_names, read_scalars
from .sldtree.body_combine import operation_record


_PAD_IDS = (32, 40)
_DRIVER_IDS = (27, 34)
_EXTRUSIONS = ((0, 71, 559, 583), (397, 421))
_ROLLBACK_DEPTHS = (
    (7927, 8219, 8315, 8411, 8721, 9245, 9357, 9469, 9989, 10061, 10133, 10677, 10721,
     11197, 11241, 11503, 11575),
    (2042, 2334, 2430, 2526, 2839, 3365, 3477, 3589, 4109, 4181, 4253, 4798, 4842, 5319,
     5363, 5625, 5697),
)
_SWAPPED_STOCK = (2000, 2292, 2388, 2484, 2797, 3323, 3435, 3547, 4067, 4139, 4211, 4756, 4800,
                  5277, 5321, 5583, 5655)
_SKETCH_EDGE_FIELDS = (
    ((449, 773), (435, 759)),
    ((457, 619), (443, 605)),
)
_INSERT_START_FIELDS = ((273, 597), (281, 767))
_STOCK_START_FIELDS = ((271, 611), (279, 781))
# The measured stock record with two free lower-corner coordinates.
_FREE_STOCK_SPAN = 2203
_STOCK_SEED = (.003, -.00425)
_ANCHORED_STOCK = (0., 0.)
_EXTRUSION_EDGE_FIELDS = ((31, 55, 228), (39, 63, 244))
_CENTER_FIELDS = (((0, 481), (1, 524)), ((0, 489), (2, 536)))
_ROLLBACK_EDGE_FIELDS = (
    ((8299, 9229, 9341, 9677, 10117, 10661, 10981, 11059, 11181),
     (2414, 3349, 3461, 3797, 4237, 4782, 5103, 5181, 5303)),
    ((8211, 9349, 9461, 9573, 9981, 10989, 11189, 11233, 11447),
     (2326, 3469, 3581, 3693, 4101, 5111, 5311, 5355, 5569)),
)
_ROLLBACK_INSERT_START = (
    (2318, 2510, 2823, 3573, 3685, 3909, 4021, 4093, 4165, 4826, 5259, 5347, 5561, 5609, 5681),
    (2422, 2518, 2831, 3357, 3805, 3917, 4029, 4173, 4245, 4790, 4834, 5189, 5267, 5617, 5689),
)
_REVERSED_ROLLBACK_INSERT_START = (
    (8203, 8395, 8705, 9453, 9565, 9789, 9901, 9973, 10045, 10705, 11137, 11225, 11439, 11487, 11559),
    (8307, 8403, 8713, 9237, 9685, 9797, 9909, 10053, 10125, 10669, 10713, 11067, 11145, 11495, 11567),
)
_ORIGINAL_EDGES = ((.040, .055), (.025, .036))
_INSERT_ORIGIN = (.018, .009)
_OUTER_EDGE_NODES = (4, 4, 1)
_PAD_LABELS = ("Stock pad", "Insert pad")
_SEED_DEPTHS = (.010, .014)
_MODE_RECORDS = Path(__file__).with_name("native_trial") / "combine-mode-records.zip"
_FREE_RECORDS = _MODE_RECORDS.with_name("combine-free-stock-records.zip")
_ADD = ("Add", 101, 102)
_COMMON = ("Common", 101, 102)
_STOCK_SUBTRACT = ("Subtract", 101, 102)
_REVERSED_SUBTRACT = ("Subtract", 102, 101)
_REVERSED_COMMON = ("Common", 102, 101)
_INSERT_START_NODES = {
    _ADD: ((6, 10, 3), (6, 10, 3)),
    _STOCK_SUBTRACT: ((4, 5, 2), (4, 4, 2)),
    _COMMON: ((4, 5, 2), (4, 4, 2)),
    _REVERSED_SUBTRACT: ((6, 11, 3), (6, 11, 3)),
    _REVERSED_COMMON: ((4, 6, 2), (4, 6, 2)),
}
_STOCK_START_NODES = {
    _ADD: ((4, 8, 3), (4, 8, 3)),
    _STOCK_SUBTRACT: ((4, 8, 3), (4, 8, 3)),
    _COMMON: ((0, 2, 1), (0, 2, 1)),
    _REVERSED_SUBTRACT: ((0, 2, 1), (0, 1, 1)),
    _REVERSED_COMMON: ((0, 2, 1), (0, 1, 1)),
}
_TRANSITION_RECORDS = {
    (_ADD, _STOCK_SUBTRACT): "Add-to-Stock-Subtract",
    (_ADD, _COMMON): "Add-to-Common",
    (_COMMON, _ADD): "Common-to-Add",
    (_STOCK_SUBTRACT, _ADD): "Stock-Subtract-to-Add",
    (_REVERSED_SUBTRACT, _REVERSED_COMMON): "Reversed-Subtract-to-Common",
}
_RESIZED_TRANSITION_RECORDS = {
    (_STOCK_SUBTRACT, _ADD): "Resized-Subtract-to-Add",
    (_ADD, _STOCK_SUBTRACT): "Resized-Add-to-Stock-Subtract",
}
_RESIZED_TRANSITION_DEPTHS = (.0125, .018)
_RESIZED_TRANSITION_OUTLINE = ((.045, .063), (.030, .045))
_STOCK_PAD_REFERENCE_PREFIX = bytes.fromhex("01 00 00 00 01 00")
_STOCK_PAD_REFERENCE_SUFFIXES = (
    bytes.fromhex("00 00 00 00 00 00 00 01 00 00 00 65 00 00 00 03 00 00 00"),
    bytes.fromhex("00 00 00 00 00 00 00 02 00 00 00 65 00 00 00 67 00 00 00 03 00 00 00"),
)
_INSERT_PAD_REFERENCE_SUFFIX = bytes.fromhex("00 00 00 00 00 00 00 01 00 00 00 66 00 00 00 03 00 00 00")
_RESIZED_RESULT_BODY_REFERENCES = bytes.fromhex("02 00 00 00 67 00 00 00 65 00 00 00")


@dataclass(frozen=True)
class _Layout:
    faces: int
    rollback_sizes: tuple[int, ...]
    stock_coordinates: tuple[int, int, int]
    insert_coordinates: tuple[int, int, int]
    starts_at_insert: bool
    upper_xy: tuple[float, float]
    upper_pad: int


_LAYOUTS = {
    _ADD: _Layout(11, (14839, 14947), (6, 11, 5), (4, 8, 5), False, (.055, .036), 1),
    _STOCK_SUBTRACT: _Layout(8, (14503, 14575), (6, 11, 5), (0, 1, 2), False, (.040, .025), 0),
    _COMMON: _Layout(6, (14295, 14343), (4, 7, 3), (0, 1, 2), True, (.040, .025), 0),
    _REVERSED_SUBTRACT: _Layout(9, (14607, 14691), (4, 5, 3), (4, 10, 5), True, (.055, .036), 1),
    _REVERSED_COMMON: _Layout(6, (14295, 14343), (4, 5, 3), (0, 3, 2), True, (.040, .025), 0),
}
_POINT_KINDS = (29, 30, 50)
_D1 = re.compile(rb'(<Dimension Name="D1">)([0-9]+(?:\.[0-9]+)?)(</Dimension>)')
_CONFIG_BOX = re.compile(re.escape(bytes.fromhex(
    "61 74 61 5f 63 01 00 00 00 01 00 00 00 53 84 f7 00 05 23 67 00 5f 00 00 00 00 00 00 00 01"
)))
MARKER = "FreeWorksNativeBodyCombine"


def _bounds(layout, depths, outline=(), inset=_INSERT_ORIGIN, stock=_ANCHORED_STOCK):
    low = (*(inset if layout.starts_at_insert else stock), 0.)
    upper_xy = tuple(outline[axis][layout.upper_pad] if axis < len(outline) else value
                     for axis, value in enumerate(layout.upper_xy))
    high = (*upper_xy, depths[layout.upper_pad])
    center = tuple((a + b) / 2 for a, b in zip(low, high, strict=True))
    return (*center, *high, *low, hypot(*(a - b for a, b in zip(high, center, strict=True))))


def _check_depths(values):
    require(len(values) == 2 and all(map(isfinite, values)) and 0. < values[0] < values[1],
            "Keep the stock pad shallower than the overlapping insert pad")


def _history_records(history):
    names = read_names(history)
    roles = [row for row in names if row.object_id in (2, 3, 4, 26, 32, 33, 40, 41)]
    require(tuple(row.object_id for row in roles) == (2, 3, 4, 26, 32, 33, 40, 41),
            "Expected the original Combine feature order")
    selection = operation_record(history, roles[-1].offset)
    require(selection in _LAYOUTS, "Expected a measured native Combine operation and operand order")
    pads = roles[4], roles[6]
    require(tuple(pad.value for pad in pads) == _PAD_LABELS,
            "The original Combine pad names differ")
    rows = [row for row in read_scalars(history, names, sw_version=17000) if row.object_id in _DRIVER_IDS]
    require(tuple(row.object_id for row in rows) == _DRIVER_IDS
            and pads[0].offset < rows[0].offset < roles[5].offset
            and pads[1].offset < rows[1].offset < roles[-1].offset, "The native Combine pad drivers are missing")
    depths = tuple(row.value for row in rows)
    _check_depths(depths)
    return roles, rows, depths, selection


def read_depths(history):
    return _history_records(history)[:3]


def _check_sketch_edges(axis, edges, inset=_INSERT_ORIGIN, stock=_ANCHORED_STOCK):
    require(len(edges) == 2 and all(map(isfinite, (*edges, inset[axis], stock[axis])))
            and stock[axis] < inset[axis] < edges[0] < edges[1],
            "Keep both rectangular sketches overlapping, with the stock ending inside the insert on both axes")


def _read_sketch_edges(history, roles, rows, axis, inset=_INSERT_ORIGIN, stock=_ANCHORED_STOCK):
    edges = tuple(unpack_from("<d", history, roles[role].offset + fields[0])[0]
                  for role, fields in zip((3, 5), _SKETCH_EDGE_FIELDS[axis], strict=True))
    _check_sketch_edges(axis, edges, inset, stock)
    _write_outline_history(history, roles, rows, axis, edges, edges)
    return edges


def _write_outline_history(history, roles, rows, axis, old, new):
    fields = []
    first, second, reverse = _EXTRUSION_EDGE_FIELDS[axis]
    for role, sketch_fields, row, previous, target in zip((3, 5), _SKETCH_EDGE_FIELDS[axis], rows, old, new, strict=True):
        fields.extend((roles[role].offset + offset, previous, target) for offset in sketch_fields)
        fields.extend((row.offset + offset, previous, target) for offset in (first, second))
        fields.append((row.offset + reverse, -previous, -target))
    return set_words(history, fields)


def _write_corner(history, start, fields, old, new):
    return set_words(history, ((start + offset, before, after)
                               for offsets, before, after in zip(fields, old, new, strict=True)
                               for offset in offsets))


def _read_corner(history, start, fields):
    corner = tuple(unpack_from("<d", history, start + offsets[0])[0] for offsets in fields)
    _write_corner(history, start, fields, corner, corner)
    return corner


def _read_inset(history, roles):
    return _read_corner(history, roles[5].offset, _INSERT_START_FIELDS)


def _free_stock(roles):
    return roles[4].offset - roles[3].offset == _FREE_STOCK_SPAN


def _read_stock(history, roles):
    require(_free_stock(roles), "The original stock sketch does not have a measured free corner")
    return _read_corner(history, roles[3].offset, _STOCK_START_FIELDS)


def _write_outline_centers(history, roles, before, after):
    changes = []
    for axis, fields in enumerate(_CENTER_FIELDS):
        positions = tuple(roles[plane].offset + offset for plane, offset in fields)
        existing = unpack_from("<d", history, positions[0])[0]
        known = (before[axis], *(_bounds(layout, _SEED_DEPTHS)[axis] for layout in _LAYOUTS.values()))
        # Earlier mode-only saves retained the nominal center of the source layout.
        require(any(near(existing, value) for value in known), "The native Combine center record changed")
        changes.extend((position, existing, after[axis]) for position in positions)
    return set_words(history, changes)


def _write_history(history, roles, rows, old, new, upper_pad, *, target_upper_pad=None):
    edits = []
    for row, previous, target in zip(rows, old, new, strict=True):
        for sign, offsets in zip((1, -1), _EXTRUSIONS, strict=True):
            edits.extend((row.offset + offset, sign * previous, sign * target) for offset in offsets)
    target_upper_pad = upper_pad if target_upper_pad is None else target_upper_pad
    edits.extend((roles[axis].offset + offset, old[upper_pad] / 2, new[target_upper_pad] / 2)
                 for axis, offset in ((1, 540), (2, 544)))
    return set_words(history, edits)


def _write_annotations(keywords, pmi, old, new):
    pmi = bytearray(pmi)
    for identity, label, previous, target in zip(_PAD_IDS, (b"Stock pad", b"Insert pad"), old, new, strict=True):
        block = re.compile(rb'<Extrusion id="%d" Name="%s"[^>]*>(?P<dims>[^<]*(?:<Dimension[^>]*>[^<]*</Dimension>)*)</Extrusion>'
                           % (identity, label))
        entries = list(block.finditer(keywords))
        require(len(entries) == 1, "Missing original native pad keyword")
        start, end = entries[0].span("dims")
        fields = list(_D1.finditer(keywords[start:end]))
        require(len(fields) == 1 and abs(float(fields[0][2]) - previous / .0254) <= .005000001,
                "The indexed pad depth disagrees with the native feature")
        keywords = keywords[:start] + _D1.sub(
            lambda row: row[1] + f"{target / .0254:.2f}".encode() + row[3], keywords[start:end]
        ) + keywords[end:]
        offset = caption_offset(pmi, b"D1@" + label, b"<DIM>", dimension_type=1)
        require(near(unpack_from(">d", pmi, offset)[0], previous), "The original native pad caption disagrees")
        pack_into(">d", pmi, offset, target)
    return keywords, bytes(pmi)


def _move_partition_coordinates(graph, axis, old, new, expected, restricted_last=None):
    changed = [Counter() for _ in old]
    for node in graph.nodes.values():
        if node.kind not in _POINT_KINDS:
            continue
        point = list(graph.value(node, "pvec"))
        for index, previous in enumerate(old):
            if near(point[axis], previous):
                if restricted_last is not None and index == len(old) - 1 and node.identity.target not in restricted_last:
                    continue
                point[axis] = new[index]
                graph.set_value(node, "pvec", point)
                changed[index][node.kind] += 1
                break
    counts = tuple(tuple(nodes[kind] for kind in _POINT_KINDS) for nodes in changed)
    require(counts == expected, "The native Combine geometry coordinates are ambiguous")


def _stock_nodes_at_zero(graph, axis, perpendicular_bounds, reversed_operands):
    """Select stock supports when unrelated line/plane origins also sit at zero."""
    nodes = set()
    for identity, node in graph.nodes.items():
        if node.kind not in _POINT_KINDS:
            continue
        point = graph.value(node, "pvec")
        if not near(point[axis], 0.):
            continue
        if node.kind == 50 and not near(graph.value(node, "normal")[2], 0.):
            continue
        if node.kind == 30 and not near(graph.value(node, "direction")[axis], 0.):
            if not any(near(point[1-axis], edge) for edge in perpendicular_bounds):
                continue
            if reversed_operands and axis == 1 and near(point[2], 0.):
                continue
        nodes.add(identity)
    return nodes


def _move_rollback_coordinates(raw, patched, offsets_by_pad, old, new):
    for offsets, previous, target in zip(offsets_by_pad, old, new, strict=True):
        for offset in offsets:
            require(near(unpack_from(">d", raw, offset)[0], previous),
                    "A native Combine rollback coordinate disagrees with its pad")
            pack_into(">d", patched, offset, target)


def _write_partition(xt, graph_codec, payload, old, new, selection, *,
                     outline_edits=(), inset_edits=(), stock_edits=(), stock_bounds=()):
    layout = _LAYOUTS[selection]
    records = frames(payload, variable=True)
    require(len(records) == 2, "Expected the Combine solid and its rollback frame")
    primary, rollback = (item[2] for item in records)
    graph = graph_codec["decode"](xt, primary)
    inventory = Counter(node.kind for node in graph.nodes.values())
    require(graph.encode(xt) == primary and inventory[12] == 1 and inventory[14] == layout.faces
            and len(rollback) in layout.rollback_sizes, "The native Combine geometry or rollback layout changed")
    _move_partition_coordinates(graph, 2, old, new, (layout.stock_coordinates, layout.insert_coordinates))
    patched = bytearray(rollback)
    offsets_by_pad = (_SWAPPED_STOCK, _ROLLBACK_DEPTHS[0]) if selection[1] == 102 else _ROLLBACK_DEPTHS
    _move_rollback_coordinates(rollback, patched, offsets_by_pad, old, new)
    insets = {axis: (before, after) for axis, before, after in inset_edits}
    stocks = {axis: (before, after) for axis, before, after in stock_edits}
    restricted_stock = {axis: _stock_nodes_at_zero(graph, axis, stock_bounds[1-axis], selection[1] == 102)
                        for axis, before, _ in stock_edits if near(before, 0.)}
    edits = {axis: (before, after) for axis, before, after in outline_edits}
    for axis in sorted(edits.keys() | insets.keys() | stocks.keys()):
        previous, target = edits.get(axis, ((), ()))
        insert_nodes = _OUTER_EDGE_NODES if selection in (_ADD, _REVERSED_SUBTRACT) else (0, 0, 0)
        counts = (_OUTER_EDGE_NODES, insert_nodes) if previous else ()
        offsets = _ROLLBACK_EDGE_FIELDS[axis]
        if selection[1] == 102:
            # Reversed rollback writes Stock first. Its coordinate records
            # start 42 bytes earlier than Insert's in the forward layout.
            offsets = tuple(at - 42 for at in offsets[1]), offsets[0]
        if not previous:
            offsets = ()
        if axis in insets:
            start, end = insets[axis]
            previous, target = (*previous, start), (*target, end)
            counts = (*counts, _INSERT_START_NODES[selection][axis])
            start_fields = _REVERSED_ROLLBACK_INSERT_START if selection[1] == 102 else _ROLLBACK_INSERT_START
            offsets = (*offsets, start_fields[axis])
        if axis in stocks:
            start, end = stocks[axis]
            previous, target = (*previous, start), (*target, end)
            counts = (*counts, _STOCK_START_NODES[selection][axis])
            # A first-slot stock body uses the same point records with its
            # shorter native operand header.
            fields = (_REVERSED_ROLLBACK_INSERT_START[axis] if selection[1] == 101
                      else tuple(at - 42 for at in _ROLLBACK_INSERT_START[axis]))
            offsets = (*offsets, fields)
        _move_partition_coordinates(graph, axis, previous, target, counts, restricted_stock.get(axis))
        _move_rollback_coordinates(rollback, patched, offsets, previous, target)
    final = graph.encode(xt)
    require(graph_codec["decode"](xt, final).nodes == graph.nodes, "The native Combine solid failed readback")
    return frame(final) + frame(patched)


def _mode_records(prefix, *, include_lightweight=True, free_stock=False):
    # These are paired result and rollback records from the project's
    # synthetic two-rectangle controls. No source sketches or document
    # metadata are taken from the controls.
    entries = ("result-history", "body-partition", "lightweight") if include_lightweight else (
        "result-history", "body-partition")
    if free_stock:
        prefix = "Transitions/" + prefix
    with ZipFile(_FREE_RECORDS if free_stock else _MODE_RECORDS) as resources:
        return tuple(resources.read(f"{prefix}/{name}") for name in entries)


def _align_stock_reference_record(history, pad_offset):
    field = pad_offset + 185
    before = history[field - len(_STOCK_PAD_REFERENCE_PREFIX):field]
    has_body_references = any(history.startswith(suffix, field + 1) for suffix in _STOCK_PAD_REFERENCE_SUFFIXES)
    require(before == _STOCK_PAD_REFERENCE_PREFIX and has_body_references and history[field] in (0x3A, 0x3B, 0x3C),
            "The native stock-pad reference record has an unknown layout")
    # The observed native transitions require this upstream field to be 0x3A
    # for their paired result records to retain the measured entity mappings.
    # A native resave may add the 103 body reference. Keep that list intact.
    return history[:field] + b"\x3a" + history[field + 1:]


def _align_insert_reference_record(history, pad_offset):
    field = pad_offset + 187
    before = history[field - len(_STOCK_PAD_REFERENCE_PREFIX):field]
    require(before == _STOCK_PAD_REFERENCE_PREFIX and history[field] in (0x3A, 0x3B, 0x3C)
            and history.startswith(_INSERT_PAD_REFERENCE_SUFFIX, field + 1),
            "The native insert-pad reference record has an unknown layout")
    return history[:field] + b"\x3a" + history[field + 1:]


def _outline_edits(before, after):
    return [(axis, previous, target) for axis, (previous, target) in enumerate(zip(before, after))
            if not all(near(a, b) for a, b in zip(previous, target, strict=True))]


def _corner_edits(before, after):
    return [(axis, old, new) for axis, (old, new) in enumerate(zip(before, after, strict=True)) if not near(old, new)]


def rewrite(data, new, selection=None, *, outline=(), inset=None, stock=None):
    from .sw2fc import xt

    archive, geometry = codecs()
    parse = archive["parse_archive"]
    source = parse(data)
    streams = {name: entry.expanded for name, entry in source.streams.items()}
    require({name for name in streams if name.endswith("-ResolvedFeatures")} == {HISTORY},
            "Expected one measured SOLIDWORKS configuration")
    history = streams[HISTORY]
    roles, rows, old, original = _history_records(history)
    selection = original if selection is None else selection
    require(selection in _LAYOUTS, "The requested native Combine layout is unavailable")
    _check_depths(new)
    free_stock = _free_stock(roles)
    require(stock is None or free_stock, "Keep the stock corner attached to the origin in this native sketch")
    old_stock = _read_stock(history, roles) if free_stock else _ANCHORED_STOCK
    final_stock = old_stock if stock is None else stock
    stock_edits = _corner_edits(old_stock, final_stock)
    old_inset = _read_inset(history, roles) if inset is not None or free_stock else _INSERT_ORIGIN
    final_inset = old_inset if inset is None else inset
    inset_edits = _corner_edits(old_inset, final_inset)
    require(not (inset_edits or stock_edits) or len(outline) == 2,
            "Both rectangular outlines are required to move a corner")
    old_outline = tuple(_read_sketch_edges(history, roles, rows, axis, old_inset, old_stock)
                        for axis in range(len(outline)))
    outline_edits = []
    final_outline = list(old_outline)
    for axis, (before, after) in enumerate(zip(old_outline, outline, strict=True)):
        _check_sketch_edges(axis, after, final_inset, final_stock)
        if not all(near(a, b) for a, b in zip(before, after, strict=True)):
            outline_edits.append((axis, before, after))
            final_outline[axis] = after
    if old == new and selection == original and not (outline_edits or inset_edits or stock_edits):
        return data
    source_layout, target_layout = _LAYOUTS[original], _LAYOUTS[selection]
    before = _bounds(source_layout, old, old_outline, old_inset, old_stock)
    after = _bounds(target_layout, new, final_outline, final_inset, final_stock)
    history = _write_history(history, roles, rows, old, new, source_layout.upper_pad,
                             target_upper_pad=target_layout.upper_pad)
    for axis, previous, target in outline_edits:
        history = _write_outline_history(history, roles, rows, axis, previous, target)
    if inset_edits:
        history = _write_corner(history, roles[5].offset, _INSERT_START_FIELDS, old_inset, final_inset)
    if stock_edits:
        history = _write_corner(history, roles[3].offset, _STOCK_START_FIELDS, old_stock, final_stock)
    partition, partition_depths = streams[PARTITION], old
    lightweight, lightweight_before = streams[LIGHTWEIGHT], before
    partition_edits = outline_edits
    partition_insets = inset_edits
    partition_stock = stock_edits
    partition_stock_bounds = tuple((value, edge[0]) for value, edge in zip(old_stock, old_outline))
    resized_result = False
    if selection != original:
        require(roles[-1].value == "Boolean result", "Keep the original name of the terminal Combine feature")
        # The result topology and rollback records must travel with their
        # corresponding native result history, since they share entity IDs.
        pair = original, selection
        transition = _TRANSITION_RECORDS.get(pair)
        seed_stock = _STOCK_SEED if free_stock else _ANCHORED_STOCK
        partition_edits = _outline_edits(_ORIGINAL_EDGES, final_outline)
        partition_insets = _corner_edits(_INSERT_ORIGIN, final_inset)
        partition_stock = _corner_edits(seed_stock, final_stock)
        partition_stock_bounds = tuple((value, edge[0]) for value, edge in zip(seed_stock, _ORIGINAL_EDGES, strict=True))
        resized_result = bool(partition_edits or partition_insets or partition_stock)
        require(transition or not (free_stock or resized_result or outline_edits or inset_edits or stock_edits),
                "This Combine operation change has no verified mapping for resized inputs")
        tail, partition, seed_lightweight = _mode_records(
            transition or f"{selection[0]}-{selection[1]}", free_stock=free_stock)
        if transition:
            history = _align_stock_reference_record(history, roles[4].offset)
        partition_depths = _SEED_DEPTHS
        resized_transition = _RESIZED_TRANSITION_RECORDS.get(pair)
        if (not free_stock and resized_transition and (_outline_edits(_ORIGINAL_EDGES, old_outline) or
                                    _corner_edits(_INSERT_ORIGIN, old_inset))
                and history.startswith(_RESIZED_RESULT_BODY_REFERENCES, roles[-1].offset + 207)):
            # A native save of an already-resized result records body 101 and
            # 103 together. Use the paired result with that alias list so the
            # original subelements resolve before SOLIDWORKS rebuilds them.
            tail, partition = _mode_records(resized_transition, include_lightweight=False)
            partition_depths = _RESIZED_TRANSITION_DEPTHS
            partition_edits = _outline_edits(_RESIZED_TRANSITION_OUTLINE, final_outline)
            history = _align_insert_reference_record(history, roles[6].offset)
        history = history[:roles[-1].offset] + tail
        require(len(lightweight) == len(seed_lightweight) and len(streams["ModelStamps"]) == 12
                and lightweight[:4] == streams["ModelStamps"][4:8],
                "The native lightweight geometry has an unexpected model stamp")
        lightweight = lightweight[:4] + seed_lightweight[4:]
        lightweight_before = _bounds(target_layout, _SEED_DEPTHS, stock=seed_stock)
    require(not partition_insets or selection in _INSERT_START_NODES,
            "The insert corner cannot be moved in this native Combine layout")
    if outline_edits or inset_edits or stock_edits or resized_result:
        history = _write_outline_centers(history, roles, before, after)
    configuration = streams[CONFIG]
    changes = {
        HISTORY: history,
        PARTITION: _write_partition(xt, geometry, partition, partition_depths, new, selection,
                                    outline_edits=partition_edits, inset_edits=partition_insets,
                                    stock_edits=partition_stock, stock_bounds=partition_stock_bounds),
        CONFIG: write_bounds(configuration, (match.end() for match in _CONFIG_BOX.finditer(configuration)
                                            if match.end() + 80 <= len(configuration)), before, after),
        LIGHTWEIGHT: write_bounds(lightweight, (4,), lightweight_before, after),
    }
    if not outline_edits or old != new:
        changes[KEYWORDS], changes[PMI] = _write_annotations(streams[KEYWORDS], streams[PMI], old, new)
    for header in (HEADER, "Header2"):
        changes[header] = write_bounds(streams[header], (len(streams[header]) - 160,), before, after)
    written = omit_display(archive, parse(archive["rewrite_archive"](source, changes, relocate=True)))
    expected = streams | changes
    expected.pop(DISPLAY, None)
    require({name: entry.expanded for name, entry in parse(written).streams.items()} == expected
            and _history_records(changes[HISTORY])[2:] == (new, selection),
            "The native Combine save failed archive readback")
    for axis, _, target in outline_edits:
        require(_read_sketch_edges(history, roles, rows, axis, final_inset, final_stock) == target,
                "The native Combine outlines failed readback")
    if inset_edits:
        require(_read_inset(history, roles) == final_inset, "The native Combine insert corner failed readback")
    if stock_edits:
        require(_read_stock(history, roles) == final_stock, "The native Combine stock corner failed readback")
    return written


def _normalize_sketch_edges(root, coordinates, inset=None):
    outline = root.findall(".//Property[@name='Geometry']//LineSegment")
    require(len(outline) == 4, "Keep the original four-line Combine sketches")
    edges = list(zip(coordinates, "XY", ("right-edge", "top-edge")))
    if inset is not None:
        edges.extend(zip(inset, "XY", ("left-edge", "bottom-edge"), strict=True))
    points = {axis: [(line, key, float(line.get(key))) for line in outline
                     for key in ("Start" + axis, "End" + axis)] for axis in "XY"}
    for coordinate, direction, marker in edges:
        endpoints = [(line, side) for line, side, value in points[direction] if abs(value - coordinate) < 1e-7]
        require(len(endpoints) == 4, "Keep both corners joined on the edited edge of the Combine sketch")
        for line, side in endpoints:
            line.set(side, marker)


def _without_appended_fillet(root, *, combine, fillet):
    group = root.find(".//Property[@name='Group']/LinkList")
    tip = root.find(".//Property[@name='Tip']/Link")
    require(group is not None and len(group) >= 2 and tip is not None
            and group[-2].get("value") == combine and group[-1].get("value") == fillet
            and tip.get("value") == fillet and int(group.get("count", "0")) == len(group),
            "Keep the new Fillet directly after the original Combine")
    group[-2].tail = group[-1].tail
    group.remove(group[-1])
    group.set("count", str(len(group)))
    tip.set("value", combine)


def _restore_combine_visibility(root):
    # FreeCAD hides the previously visible Combine when it adds the Fillet.
    visibility = root.find(".//Property[@name='Visibility']/Bool")
    require(visibility is not None, "The original Combine visibility property is missing")
    visibility.set("value", "true")


def _live(doc, body, *, mode_edits=False, outline_axes=0, inset_edits=False, stock_edits=False,
          appended_fillet=None):
    from .body_combine import BodyCombine
    from .native_ujoint_bundle import _model_state

    tip = body.Tip if appended_fillet is None else appended_fillet.Base[0]
    require(tip is not None and isinstance(getattr(tip, "Proxy", None), BodyCombine),
            "Keep the original native Combine feature")
    pads = tip.BaseFeature, tip.Tool
    require(all(pad is not None and pad.TypeId == "PartDesign::Pad" and pad.BaseFeature is None and pad.Profile
                for pad in pads) and {pad.Label for pad in pads} == set(_PAD_LABELS),
            "Keep both independent native pad inputs attached to Combine")
    selection = (tip.Operation, *((101 if pad.Label == _PAD_LABELS[0] else 102) for pad in pads))
    require(selection in _LAYOUTS, "The native Combine layout does not support this operation or operand order")
    if selection[1] == 102:
        pads = pads[::-1]
    depths = tuple(pad.Length.Value / 1000 for pad in pads)
    _check_depths(depths)
    editable = {pad.Name: {"Shape", "AddSubShape", "Length"} for pad in pads}
    editable.update({tip.Name: {"Shape"}, body.Name: {"Shape"}})
    if mode_edits:
        editable[tip.Name].update(("Operation", "BaseFeature", "Tool"))
    for pad in pads:
        editable[pad.Profile[0].Name] = {"Shape"}
    # FreeCAD regenerates the datum face after FCStd restore. Its placement
    # and attachment still have to match the original model.
    for obj in body.Group:
        if obj.TypeId == "PartDesign::Plane":
            editable[obj.Name] = {"Shape"}
    outline = tuple(tuple(round(getattr(pad.Shape.BoundBox, key) / 1000, 12) for pad in pads)
                    for key in ("XMax", "YMax")[:outline_axes])
    corners = tuple(tuple(round(getattr(pad.Shape.BoundBox, key) / 1000, 12) for key in ("XMin", "YMin"))
                    if enabled else default for pad, enabled, default in zip(
                        pads, (stock_edits, inset_edits), (_ANCHORED_STOCK, _INSERT_ORIGIN), strict=True))
    stock, inset = corners
    normalizers = {}
    if outline:
        for axis, edges in enumerate(outline):
            _check_sketch_edges(axis, edges, inset, stock)
        _check_rectangular_inputs(pads, depths, outline, inset, stock)
        normalizers = {pad.Profile[0].Name: partial(_normalize_sketch_edges,
                       coordinates=tuple(edges[index] * 1000 for edges in outline),
                       inset=tuple(value * 1000 for value in corners[index]) if mutable else None)
                       for index, (pad, mutable) in enumerate(zip(pads, (stock_edits, inset_edits), strict=True))}
    omitted = ()
    if appended_fillet is not None:
        normalizers[body.Name] = partial(_without_appended_fillet, combine=tip.Name, fillet=appended_fillet.Name)
        normalizers[tip.Name] = _restore_combine_visibility
        omitted = (appended_fillet.Name,)
    model = _model_state(doc, editable_properties=editable, restored_grid=True, stable_object_order=True,
                         property_normalizers=normalizers, omitted_objects=omitted)
    return model, depths, selection, outline, inset, stock


def _check_rectangular_inputs(pads, depths, outline=(), inset=_INSERT_ORIGIN, stock_origin=_ANCHORED_STOCK):
    import FreeCAD as App
    import Part

    from .body_transform import matches_solid

    stock, insert = pads
    right, top = (*outline, *_ORIGINAL_EDGES[len(outline):])
    x0, y0 = (1000 * value for value in inset)
    sx, sy = (1000 * value for value in stock_origin)
    require(matches_solid(stock.Shape, Part.makeBox(right[0] * 1000 - sx, top[0] * 1000 - sy,
                                                   1000 * depths[0], App.Vector(sx, sy, 0)))
            and matches_solid(insert.Shape, Part.makeBox(right[1] * 1000 - x0, top[1] * 1000 - y0,
                                                        1000 * depths[1], App.Vector(x0, y0, 0))),
            "Keep the measured two rectangular Combine inputs")


def remember(doc, body, path):
    try:
        if read_format(path) != 17000:
            return
        data = Path(path).read_bytes()
        archive, _ = codecs()
        history = archive["parse_archive"](data).streams[HISTORY].expanded
        roles, rows, old, original = _history_records(history)
        outline_axes = 0
        allow_inset = allow_stock = False
        free_stock = _free_stock(roles)
        attempts = [(2, True, free_stock)] if original in _INSERT_START_NODES else []
        for count, moving_inset, moving_stock in (*attempts, (2, False, False), (1, False, False)):
            try:
                origin = _read_inset(history, roles) if moving_inset else _INSERT_ORIGIN
                stock_origin = _read_stock(history, roles) if moving_stock else _ANCHORED_STOCK
                old_outline = tuple(_read_sketch_edges(history, roles, rows, axis, origin, stock_origin)
                                    for axis in range(count))
                state, live, selection, outline, inset, stock = _live(
                    doc, body, mode_edits=not free_stock or moving_stock, outline_axes=count,
                    inset_edits=moving_inset, stock_edits=moving_stock)
                if all(near(a, b) for former, current in zip(old_outline, outline, strict=True)
                       for a, b in zip(former, current, strict=True)) and all(
                           near(a, b) for a, b in zip((*origin, *stock_origin), (*inset, *stock), strict=True)):
                    outline_axes = count
                    allow_inset = moving_inset
                    allow_stock = moving_stock
                    break
            except (AttributeError, StructError, ValueError):
                pass
        if not outline_axes:
            state, live, selection, _, _, _ = _live(doc, body, mode_edits=not free_stock)
        require(original == selection and all(near(a, b) for a, b in zip(old, live, strict=True)),
                "The measured Combine pad depths differ from the native history")
    except (AttributeError, KeyError, OSError, StructError, ValueError):
        return
    doc.Meta = {**doc.Meta, MARKER: json.dumps(
        {"source": sha256(data).hexdigest(), "model": state, "selection": original,
         "mode_edits": not free_stock or allow_stock, "width_edits": bool(outline_axes),
         "outline_axes": outline_axes, "insert_origin_edits": allow_inset, "stock_origin_edits": allow_stock})}


def write(doc, body, source, target):
    stamp = json.loads(doc.Meta[MARKER])
    data = source.read_bytes()
    require(sha256(data).hexdigest() == stamp["source"], "The native Combine source changed after Open")
    mode_edits = stamp.get("mode_edits", False)
    axes = stamp.get("outline_axes", int(stamp.get("width_edits", False)))
    allow_inset = stamp.get("insert_origin_edits", False)
    allow_stock = stamp.get("stock_origin_edits", False)
    model, depths, selection, outline, inset, stock = _live(
        doc, body, mode_edits=mode_edits, outline_axes=axes, inset_edits=allow_inset, stock_edits=allow_stock)
    original = tuple(stamp.get("selection", _ADD))
    if selection != original:
        require(mode_edits, "Reopen the native part to save changes to the Combine operation or operand order")
        pads = body.Tip.BaseFeature, body.Tip.Tool
        if not outline:
            _check_rectangular_inputs(pads if selection[1] == 101 else pads[::-1], depths)
    require(model == stamp["model"], "Keep the original sketches and Combine inputs while editing pad depths")
    with target.open("xb") as output:
        output.write(rewrite(data, depths, selection, outline=outline, inset=inset if allow_inset else None,
                             stock=stock if allow_stock else None))
    verify_saved(body, target, depths, selection)
    require(source.read_bytes() == data, "The native Combine source changed during Save As")


def verify_saved(body, target, depths, selection):
    from .body_transform import matches_solid
    from .part import exact_bodies, reference_shape
    from .sldtree import read_tree

    tree = read_tree(str(target))
    pads = [feature for feature in tree["features"] if feature.get("kind") == "separate_body_pad"] if tree else []
    parents = [_PAD_LABELS[operand - 101] for operand in selection[1:]]
    require(tree and tree.get("native_body_combine") and tree["features"][-1].get("operation") == selection[0]
            and tree["features"][-1].get("parents") == parents
            and len(pads) == 2 and all(near(pad["depth"] / 1000, value) for pad, value in zip(pads, depths))
            and matches_solid(body.Shape, reference_shape(exact_bodies(str(target), use_bridge=False))),
            "The staged native Combine disagrees with the editable depths or the resulting solid")
