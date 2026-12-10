# SPDX-License-Identifier: LGPL-2.1-or-later
"""Author new driving circles in a measured SOLIDWORKS through-cut sketch."""

from dataclasses import dataclass
from math import hypot
import re
from struct import pack, pack_into, unpack_from

from .native_body_position import require
from .native_circular_cut_remove import _cut_references, compact_display_selectors, display_bounds, live_curve_identities
from .native_linear_grid_attribution import face_identity, producer
from .native_patterned_cut_topology import append_bores, assign, fields
from .native_patterned_pmi import PAGE_SIZE, _database, _record, read_hash_rows
from .sldtree.archive import read_classes, read_names, read_scalars
from .sldtree.raw_array_sketches import _record_heads, _tables


@dataclass(frozen=True)
class AddedBore:
    name: str
    center: tuple[float, float]
    radius: float


def _wide(name):
    return b"\xff\xfe\xff" + bytes((len(name),)) + name.encode("utf-16-le")


def _sketch_records(history, donor, slot, identity, bore):
    center_at, radial_at, curve_at = (offset - 4 for offset in donor)
    center = bytearray(history[center_at:center_at + 142])
    radial = bytearray(history[radial_at:radial_at + 152])
    curve = bytearray(history[curve_at:curve_at + 112])
    pack_into("<I", center, 0, 2 * identity)
    pack_into("<I", radial, 0, 2 * identity - 1)
    x, y = bore.center
    pack_into("<2d", center, 70, x, y)
    pack_into("<2d", radial, 70, x + bore.radius, y)
    pack_into("<H", radial, 92, slot)
    pack_into("<I", curve, 0, identity)
    pack_into("<2H", curve, 68, 2 * slot + 1, 2 * slot + 1)
    pack_into("<H", curve, 88, 2 * slot)
    return center + radial, curve


def _display_record(donor, ordinal, bore):
    display = bytearray(donor)
    old_r = unpack_from("<d", display, 755)[0] / 2
    require(old_r > 0, "Invalid donor diameter for the new circular display.")
    x, y = bore.center
    old_x, old_y = unpack_from("<2d", display, 771)
    tx, ty = unpack_from("<2d", display, 426)
    ratio = bore.radius / old_r
    pack_into("<I", display, 39, 11 + ordinal)
    pack_into("<I", display, 669, ordinal)
    pack_into("<2d", display, 426, x + (tx - old_x) * ratio, y + (ty - old_y) * ratio)
    for at in (771, 819):
        pack_into("<2d", display, at, x, y)
    for at in (755, 1013):
        pack_into("<d", display, at, 2 * bore.radius)
    pack_into("<d", display, 747, unpack_from("<d", display, 747)[0] * ratio)
    pack_into("<d", display, 989, hypot(x, y) or 2 * bore.radius)
    return display


def allocator_slot(header):
    classes = read_classes(header)
    logs, = [at for at, name in classes if name == "suObList"]
    owner, = [at for at, name in classes if name == "moExtObject_c"]
    require(logs < owner - 10 and header[owner - 6:owner - 4] == bytes(2),
            "Unexpected native model-header object allocator.")
    return owner - 10


def annotation_allocator_slot(config, classes):
    blocks, = [at for at, name in classes if name == "moSketchBlockMgr_c"]
    offset = blocks - 12
    marker = b"\xff\xff\0\0\x10\0moFeatColorTab_c" + bytes(6)
    require(config[:offset].endswith(marker) and config[offset + 4:blocks] == bytes(8),
            "Unexpected native configuration annotation allocator.")
    return offset


def history_after_addition(history, source, added, next_object_id):
    names = read_names(history)
    cut, = [row.offset for row in names if row.value == source.labels[-1] and row.object_id is not None]
    all_rows = read_scalars(history, names, sw_version=17000)
    rows = [row for row in all_rows if source.sketch_at < row.offset < cut]
    tables = [(records, points) for at, records, points in _tables(history, _record_heads(history))
              if source.sketch_at < at < cut]
    live = [row for row in rows if not row.retired]
    count, span = len(live), len(rows)
    require(count == len(source.bores) and span == source.driver_count
            and [points for _, points in tables] == [True, False],
            "This native sketch cannot append circles to its stored contour records.")
    point_records, curve_records = [records for records, _ in tables]
    identities = [unpack_from("<I", history, at - 4)[0] for at in curve_records]
    physical = len(curve_records)
    require(count <= physical <= span and len(point_records) == 2 * physical
            and identities == sorted(set(identities)) and 1 <= identities[0] <= identities[-1] <= span,
            "The source circle IDs do not follow the measured native allocation order.")
    for i, (identity, at) in enumerate(zip(identities, curve_records, strict=True)):
        require(unpack_from("<HH", history, at + 64) == (2 * i + 1, 2 * i + 1)
                and unpack_from("<H", history, at + 84) == (2 * i,)
                and unpack_from("<I", history, point_records[2 * i] - 4) == (2 * identity,)
                and unpack_from("<I", history, point_records[2 * i + 1] - 4) == (2 * identity - 1,),
                "Unexpected native circle and point allocation.")
    points_at = curve_records[0] - 20
    curves_at = curve_records[-1] - 4 + 112
    drivers_at = rows[-1].offset + 103
    start, end, class_shift = display_bounds(history, rows, cut)
    blind = source.blind_depth is not None
    tail = bytearray(history[end:cut])
    reserved_displays, = unpack_from("<I", tail, 204)
    compact = blind and reserved_displays < physical
    if compact:
        compact_display_selectors(tail, span=span, physical=physical, count=count, class_shift=class_shift,
                                  live_curve_ids=live_curve_identities(history, live, curve_records))
    require(points_at - (point_records[-1] - 4) == (142 if history[point_records[-1] + 37] == 5 else 152)
            and history[points_at:curve_records[0] - 4] == pack("<6HI", 0, 0, 0, physical, 0, 0, 1)
            and history[curves_at:rows[0].name_offset - 8] == bytes(26) + pack("<H", span)
            and (compact or reserved_displays == span or blind and reserved_displays == physical),
            "Unexpected point, circle, dimension or display record boundaries.")
    last = live[-1]
    donor_slot = max(i for i, at in enumerate(curve_records) if history[at + 37] == 4)
    donor = (*point_records[2 * donor_slot:2 * donor_slot + 2], curve_records[donor_slot])
    require(donor[1] - donor[0] == 142 and all(history[at + 37] == 4 for at in donor),
            "The replacement sketch has no active circle template.")
    driver = history[last.name_offset - 8:last.offset + 103]
    name = _wide(source.bores[-1].name)
    scalar = last.offset - last.name_offset + 8
    display = history[end - 1537:end]
    link = history[end + 212:end + 280]
    ordinal = source.bores[-1].pmi_id - 11
    require(driver[10:10 + len(name)] == name and display[37:39] == bytes(2)
            and unpack_from("<I", display, 669) == (ordinal,)
            and link.startswith(pack("<2H", 0x80d3 + class_shift, 1)),
            "Unexpected diameter display and sketch-circle association.")

    last_id = max(row.object_id for row in (*names, *all_rows) if row.object_id is not None)
    first_id = max(next_object_id, last_id + 1)
    require(first_id + len(added) < 2**31, "The native object ID allocator is out of range.")
    points, curves, drivers, displays, links = [], [], [], [], []
    for i, bore in enumerate(added):
        # Compacted sketches reuse a table slot but reserve the old circle and display IDs.
        slot = physical + i
        ordinal = span + i
        point_pair, curve = _sketch_records(history, donor, slot, ordinal + 1, bore)
        points.append(point_pair)
        curves.append(curve)
        parameter = bytearray(driver)
        pack_into("<d", parameter, scalar, 2 * bore.radius)
        pack_into("<I", parameter, scalar + 11, first_id + i)
        pack_into("<H", parameter, scalar + 45, slot)
        parameter[10:10 + len(name)] = _wide(bore.name)
        drivers.append(parameter)
        displays.append(_display_record(display, ordinal, bore))
        association = bytearray(link)
        pack_into("<I", association, 4, ordinal + 1)
        pack_into("<I", association, 10, reserved_displays + i if compact else ordinal)
        links.append(association)

    after = span + len(added)
    active = count + len(added)
    stored = physical + len(added)
    prefix = bytearray(history[:start])
    pack_into("<H", prefix, start - 2, active)
    pack_into("<H", prefix, rows[0].name_offset - 10, after)
    pack_into("<H", prefix, point_records[0] - 14, 2 * stored)
    pack_into("<H", prefix, curve_records[0] - 14, stored)
    for at, pieces in ((drivers_at, drivers), (curves_at, curves), (points_at, points)):
        prefix[at:at] = b"".join(pieces)
    # The first count reserves the diameter display IDs. The second counts the live links.
    pack_into("<2I", tail, 204, reserved_displays + len(added), active)
    tail[212:212] = b"".join(links)
    cut_bytes = _cut_references(bytearray(history[cut:]), source.labels[-1], added=len(added),
                                 class_shift=class_shift, blind=blind)
    floor_selectors = {span + i + 1: reserved_displays + i for i in range(len(added))} if compact else None
    return (bytes(prefix) + history[start:end] + b"".join(displays) + tail + cut_bytes,
            first_id + len(added), floor_selectors)


def annotations_after_addition(keywords, pmi, source, added, length_format, identity):
    unit, places = length_format
    owner = re.compile(rb'<Sketch id="%d" [^>]*>(.*?)</Sketch>' % source.sketch_id)
    entry, = owner.finditer(keywords)
    rows = read_hash_rows(pmi)
    items = []
    for i, bore in enumerate(added, 11 + source.driver_count):
        value = f"{2 * bore.radius / unit:.{places}f}"
        if places:
            value = value.rstrip("0").rstrip(".")
        items.append(f'<Dimension Name="{bore.name}">&lt;MOD-DIAM&gt;{value}</Dimension>'.encode())
        caption = f"{bore.name}@{source.labels[2]}".encode()
        rows.insert(0, _record(identity, caption, b"Diameter", 2 * bore.radius,
                               b"<MOD-DIAM><DIM>", 0, i, precision=places))
    start = entry.start(1)
    result = pmi[:2 * PAGE_SIZE] + _database(reversed(rows))[2 * PAGE_SIZE:]
    require(read_hash_rows(result) == rows, "The new native annotation store failed readback.")
    return keywords[:start] + b"".join(items) + keywords[start:], result


def cut_producer(graph, donor_surface, cut_id):
    donor_face = graph.value(donor_surface, "owner").target
    attr = face_identity(graph, donor_face)
    require(attr is not None, "The original bore has no native face ID.")
    path, signature = producer(graph, attr)
    kind = 81 if donor_surface.kind == 50 else 83
    require(len(path) == 7 and path[:2] == [kind, cut_id] and len(signature) == 2
            and (kind == 83 or path[4] == 1 and path[6] == 0),
            "The original bore face belongs to a different feature.")
    definition = graph.value(graph.nodes[attr], "definition").target
    return path, definition


def _append_face_identity(graph, seed, surface, contour_id, floor_selector=None):
    path, definition = seed
    attributes = [node for node in graph.nodes.values()
                  if node.kind == 81 and graph.value(node, "definition").target == definition]
    entries = [producer(graph, node.identity.target) for node in attributes]
    slot = 5 if surface.kind == 50 else 4
    contour = list(path)
    if slot == 5:
        contour[slot] = contour_id - 1 if floor_selector is None else floor_selector
    else:
        contour[slot] = contour_id
    require(not any(words == contour if slot == 5 else words[:5] == contour[:5] for words, _ in entries),
            "The new cut contour already has a native face identity.")
    tail, = [node for node in attributes if not graph.value(node, "next_of_type").target]
    revision = max(old[0] for _, old in entries) + 1
    require(0 < revision < 2**31, "The native face revision is out of range.")

    face = graph.value(surface, "owner").target
    ref, node_type = type(tail.identity), type(tail)
    first = max(graph.nodes) + 1
    highest = max(graph.value(node, "node_id") for node in graph.nodes.values()
                  if "node_id" in fields(graph, node)) + 1
    graph.nodes[first] = node_type(82, ref(first), len(contour), [contour])
    graph.nodes[first + 1] = node_type(82, ref(first + 1), 2, [[revision, 0]])
    identity = first + 2
    graph.nodes[identity] = node_type(81, ref(identity), 4, [
        highest, ref(definition), ref(face), ref(0), ref(0), ref(0), tail.identity,
        [ref(0), ref(0), ref(first), ref(first + 1)],
    ])
    assign(graph, tail, "next_of_type", identity)
    assign(graph, graph.nodes[face], "attributes_groups", identity)
    body, = [node for node in graph.nodes.values() if node.kind == 12]
    world, = [node for node in graph.nodes.values() if node.kind == 101]
    for node, field in ((body, "highest_node_id"), (world, "highest_id"), (world, "current_id")):
        graph.set_value(node, field, max(graph.value(node, field), highest))


def append_cut_bore(graph, seed, depth, bore, contour_id, *, blind_depth=None, floor_seed=None,
                    floor_selector=None):
    previous = max(graph.nodes)
    append_bores(graph, [bore.center], depth, bore.radius, blind_depth=blind_depth)
    wall, = [node for key, node in graph.nodes.items() if key > previous and node.kind == 51]
    _append_face_identity(graph, seed, wall, contour_id)
    if blind_depth is not None:
        floor, = [node for key, node in graph.nodes.items() if key > previous and node.kind == 50]
        _append_face_identity(graph, floor_seed, floor, contour_id, floor_selector)
