# SPDX-License-Identifier: LGPL-2.1-or-later
"""Rewrite independently dimensioned circular contours in native through and blind cuts."""

from dataclasses import dataclass
from hashlib import sha256
from itertools import combinations
from math import dist, hypot, isfinite
import re
from struct import pack, pack_into, unpack_from
from xml.etree.ElementTree import fromstring

from . import native_archive_cache, native_cylinder_2024_records as cylinder, native_patterned_cut_topology as topology
from .native_circular_cut_add import (
    allocator_slot, annotation_allocator_slot, annotations_after_addition, append_cut_bore, cut_producer,
    history_after_addition,
)
from .native_circular_cut_remove import annotations_after_removal, history_after_removal
from .native_body_position import (
    CONFIG, HEADER, HISTORY, KEYWORDS, LIGHTWEIGHT, PARTITION, codecs, near, require, write_bounds,
)
from .native_counterbore_pmi import PMI, caption_offset
from .native_patterned_cut_radius_rollback import frame, frames
from .native_straight_weldment_save import set_words
from .sldtree.archive import circle_diameter_state, read_classes, read_names, read_scalars
from .sldtree.model import NameRecord
from .sldtree.raw_array_sketches import _point, _record_heads, _segment, _tables
from .sw2fc import xt

_DISPLAY_CACHE = pack("<4I", 8, 16, 1, 1)
_ACTIVE_DISPLAY_ALIASES = (b"\xd0\x80", b"\xd2\x80")
_SUPPRESSED_DISPLAY_ALIASES = (b"\xcf\x80",)
_VERSION_HISTORY = "_MO_VERSION_17000/History"


@dataclass(frozen=True)
class Bore:
    name: str
    segment: int
    scalar: int
    point: int
    center_point: int
    display_offsets: tuple[int, int]
    pmi_id: int
    object_id: int
    center: tuple[float, float]
    radius: float


@dataclass(frozen=True)
class BlindDepth:
    value: float
    offsets: tuple[int, int, int, int]


@dataclass(frozen=True)
class Model:
    stock: cylinder.Cylinder
    stock_owners: tuple[NameRecord, NameRecord]
    labels: tuple[str, str, str, str]
    sketch_id: int
    cut_id: int
    sketch_at: int
    driver_count: int
    bores: tuple[Bore, ...]
    blind_depth: BlindDepth | None = None
    suppressed: bool = False


def radius_from_driver(original_radius_m, diameter_mm):
    """Preserve source precision when the imported driving diameter is untouched."""
    if diameter_mm == 2000 * original_radius_m:
        return original_radius_m
    radius_m = diameter_mm / 2000
    require(radius_m != original_radius_m, "The diameter change is too small to store in this SOLIDWORKS part.")
    return radius_m


def candidate(tree):
    features = [item for item in tree["features"] if item.get("kind") != "plane"]
    if len(features) != 4:
        return None
    _, _, sketch, cut = features
    suppressed = cut.get("suppressed") and cut.get("end") == "blind" and cut.get("saved_configuration_suppression")
    if (sketch.get("type") != "ProfileFeature" or sketch.get("parents") != ["Front Plane"]
            or cut.get("type") != "Cut" or cut.get("operation") != "cut"
            or cut.get("end") not in ("through_all", "blind") or cut.get("parents") != [sketch["name"]]
            or any(item.get("suppressed") for item in features[:-1]) or (cut.get("suppressed") and not suppressed)
            or any(cut.get(k) for k in ("both_directions", "draft", "thin", "flip_side_to_cut"))
            or len({item["name"] for item in features}) != 4):
        return None
    return features


def _diameter_selector(history, at, count, *, retired=False):
    require(circle_diameter_state(history, at) == int(retired),
            "Unrecognized native circle constraint and handle.")
    selector, = unpack_from("<H", history, at + 45)
    require(selector < count, "The native diameter refers outside the sketch segment table.")
    return selector


def _display_caches(history, start, end, aliases=_ACTIVE_DISPLAY_ALIASES):
    # Each diameter has one display record and a second value cache 258 bytes later.
    caches = []
    for match in re.finditer(re.escape(_DISPLAY_CACHE), history[start:end]):
        cached = start + match.end()
        direct = cached - 258
        leader = direct - 329
        if (leader - 4 >= start and cached + 14 <= end
                and history[leader - 4:leader] == b"\xff\xfe\xff\0"
                and history[leader + 24:leader + 28] == pack("<I", 17)
                and history[direct + 8:direct + 16] == pack("<d", -1)
                and history[cached + 8:cached + 12] == b"\xff\xfe\xff\0"
                and history[cached + 12:cached + 14] in aliases):
            caches.append((direct, cached))
    return caches


def _blind_depth(history, feature, owner, rows, names):
    require(len(rows) == 1, "Expected one native driving dimension for the blind cut.")
    row, = rows
    at = row.offset
    value = row.value
    fields = at, at + 71, at + 559, at + 583
    label = feature["name"]
    display_aliases = _SUPPRESSED_DISPLAY_ALIASES if feature.get("suppressed") else _ACTIVE_DISPLAY_ALIASES
    require(names[row.name_offset] == "D1" and row.object_id is not None and not row.retired
            and owner.offset < row.name_offset < at
            and any(dim.get("name") == f"D1@{label}" and near(dim.get("system_value", -1), value)
                    for dim in feature.get("dimensions", ()))
            and near(feature.get("depth", -1) / 1000, value)
            and history[at - 6:at] == b"\xff\xfe\xff\0\0\0"
            and history[at + 555:at + 559] == b"\xff" * 4
            and history[at + 567:at + 583] == _DISPLAY_CACHE
            and history[at + 591:at + 595] == b"\xff\xfe\xff\0"
            and history[at + 595:at + 597] in display_aliases
            and all(near(unpack_from("<d", history, field)[0], value) for field in fields),
            "The native blind-cut depth and display records disagree.")
    return BlindDepth(value, fields)


def _history_model(tree, history):
    features = candidate(tree)
    require(features is not None, "Expected cylindrical stock, a circular sketch, and a through or blind cut.")
    stock = cylinder.tree_cylinder({"features": features[:2]})
    require(stock is not None and stock.plane == "Front Plane" and not stock.reversed and stock.diameter,
            "Unexpected stock cylinder layout.")
    sketch = features[2]["sketch"]
    segments = sketch.get("segments", ())
    count = len(segments)
    dimensions = {dim["name"]: dim for dim in sketch.get("dimensions", ())}
    placement = sketch.get("to_model", {})
    require(count and len(dimensions) == count and not sketch.get("relations")
            and tuple(placement.get("rotation", ())) == stock.rotation
            and placement.get("origin") == [0, 0, 0] and placement.get("scale") == 1,
            "Expected a circular hole sketch with one dimension per contour on the stock plane.")
    labels = tuple(item["name"] for item in features)
    names = read_names(history)
    owners = [next((item for item in names if item.value == label and item.object_id is not None), None)
              for label in labels]
    require(None not in owners and [item.offset for item in owners] == sorted({item.offset for item in owners}),
            "The native sketch and cut owners do not agree with the history.")
    owner, cut = owners[-2:]
    names_by_offset = {item.offset: item.value for item in names}
    rows = read_scalars(history, names, sw_version=17000)
    require(len(rows) >= count + 2 and all(a.offset < d.offset < b.offset
                for a, d, b in zip(owners[:2], rows[:2], owners[1:3], strict=True))
            and [names_by_offset[row.name_offset] for row in rows[:2]] == ["D1", "D1"]
            and near(rows[0].value, 2 * stock.radius) and near(rows[1].value, stock.depth),
            "The source's stock and hole dimensions could not be identified.")
    cut_rows = [row for row in rows[2:] if row.offset > cut.offset]
    blind = None
    if features[-1]["end"] == "blind":
        blind = _blind_depth(history, features[-1], cut, cut_rows, names_by_offset)
    else:
        require(not cut_rows, "Unexpected driving dimensions on the through-all cut.")
    drivers = rows[2:len(rows) - len(cut_rows)]
    ids = [row.object_id for row in drivers]
    require(all(owner.offset < row.offset < cut.offset - 61 and row.object_id is not None
                and row.object_id > owner.object_id and row.object_id != cut.object_id for row in drivers)
            and ids == sorted(set(ids)),
            "The source hole drivers are outside the measured native records.")

    tables = [(records, is_points) for at, records, is_points in _tables(history, _record_heads(history))
              if owner.offset < at < cut.offset]
    span = len(drivers)
    require([points for _, points in tables] == [True, False],
            "Expected the owned circle and point tables.")
    point_records, curve_records = (records for records, _ in tables)
    require(count <= len(curve_records) <= span and len(point_records) == 2 * len(curve_records),
            "Expected a radial point and center point for every circle, including retired circles.")
    roster = [_point(history, offset) for offset in point_records]
    aliases = _SUPPRESSED_DISPLAY_ALIASES if features[-1].get("suppressed") else _ACTIVE_DISPLAY_ALIASES
    display_caches = _display_caches(history, drivers[-1].offset, cut.offset, aliases)
    require(len(display_caches) == count, "Expected a display record for each native driving diameter.")
    bores = []
    used_points = set()
    cached_rows = iter(display_caches)
    selectors = [_diameter_selector(history, row.offset, span, retired=row.retired) for row in drivers]
    latest = {selector: row.offset for selector, row in zip(selectors, drivers, strict=True)}
    for pmi_id, (row, selector) in enumerate(zip(drivers, selectors, strict=True), 11):
        at = row.offset
        name = names_by_offset[row.name_offset]
        require(re.fullmatch(r"D[1-9][0-9]*", name) is not None, "Unexpected native hole dimension name.")
        retired = row.retired
        # Native saves can omit a retired trailing circle and reuse its table index.
        if latest[selector] != at:
            require(retired, "Two active diameter drivers refer to the same circle.")
            continue
        if retired and selector >= len(curve_records):
            continue
        require(selector < len(curve_records), "An active diameter refers to a missing circle.")
        circle_at = curve_records[selector]
        require(history[circle_at + 37] == (5 if retired else 4),
                "Native circle and driving diameter retirement flags disagree.")
        slot, = unpack_from("<H", history, circle_at + 64)
        center_slot, = unpack_from("<H", history, circle_at + 84)
        require(slot != center_slot and all(index < len(point_records) for index in (slot, center_slot))
                and not {slot, center_slot} & used_points,
                "The native hole centers and radial points must be distinct sketch points.")
        used_points.update((slot, center_slot))
        require(all(history[point_records[index] + 37] == (5 if retired else 4) for index in (slot, center_slot)),
                "Native circle and point retirement flags disagree.")
        if retired:
            continue
        circle = _segment(history, circle_at, roster)
        require(circle is not None and circle.get("full_circle") and not circle.get("construction"),
                "The native hole driver does not identify a full circle.")
        matches = [segment for segment in segments if segment.get("kind") == "arc" and segment.get("full_circle")
                   and not segment.get("construction") and segment["center"] == circle["center"]
                   and near(segment["radius"] / 1000, circle["radius"] / 1000)]
        require(len(matches) == 1, "The typed hole circle disagrees with the editable sketch.")
        dim = dimensions.get(name + "@" + labels[2], {})
        require(dim.get("text", "").startswith("<MOD-DIAM>") and dim.get("driving") is not False
                and near(dim.get("system_value", -1), row.value)
                and near(circle["radius"] / 1000, row.value / 2),
                "The original indexed diameter disagrees with its native circle.")
        center = tuple(v / 1000 for v in circle["center"][:2])
        direct, cached = next(cached_rows, (None, None))
        require(direct is not None, "Missing display record for an active hole dimension.")
        display_distance, = unpack_from("<d", history, cached - 24)
        distance = hypot(*center)
        require(all(near(unpack_from("<d", history, offset)[0], row.value) for offset in (direct, cached))
                and all(near(x, y) for offset in (direct + 16, direct + 64)
                        for x, y in zip(unpack_from("<2d", history, offset), center, strict=True))
                and (near(display_distance, distance) or (near(distance, 0) and near(display_distance, row.value))),
                "The original display record disagrees with its driving diameter or center.")
        bores.append(Bore(name, matches[0]["index"], at, point_records[slot] + 66, point_records[center_slot] + 66,
                          (direct - at, cached - at), pmi_id, row.object_id, center, row.value / 2))
    require(len(bores) == count and len({bore.name for bore in bores}) == count
            and len(used_points) == len(point_records),
            "The sketch does not have one active dimension per contour.")
    return Model(stock, tuple(owners[:2]), labels, owner.object_id, cut.object_id, owner.offset, span, tuple(bores),
                 blind, bool(features[-1].get("suppressed")))


def _validate_geometry(centers, radii, stock_radius, depth, *, cut_depth=None):
    require(cylinder.supported_sizes(stock_radius, depth), "The stock radius and depth must be 1 to 100 mm.")
    require(radii and len(radii) == len(centers) and all(isfinite(r) and .0005 <= r < stock_radius for r in radii)
            and all(len(center) == 2 and hypot(*center) + r < stock_radius - 1e-6
                    for center, r in zip(centers, radii, strict=True))
            and all(r + s + 1e-6 < dist(a, b)
                    for (a, r), (b, s) in combinations(zip(centers, radii, strict=True), 2)),
            "Holes must stay separate and inside the stock.")
    require(cut_depth is None or isfinite(cut_depth) and 1e-6 < cut_depth < depth - 1e-6,
            "The blind cut must finish inside the stock.")


def _move_display_fields(history, bore, target, copies, radius):
    # The diameter display stores two center copies, the leader position and the distance from the origin.
    direct, cached = copies
    leader = bore.scalar + direct - 329
    require(history[leader - 4:leader] == b"\xff\xfe\xff\0"
            and history[leader + 24:leader + 28] == pack("<I", 17),
            "Unexpected native diameter leader record.")
    fields = []
    for index, (old, new) in enumerate(zip(bore.center, target, strict=True)):
        fields.extend((at + index * 8, old, new) for at in (
            bore.center_point, bore.scalar + direct + 16, bore.scalar + direct + 64))
        at = leader + index * 8
        original, = unpack_from("<d", history, at)
        require(isfinite(original), "The original diameter leader position is invalid.")
        fields.append((at, original, original + (new - old)))
    at = bore.scalar + cached - 24
    original, = unpack_from("<d", history, at)
    distance = hypot(*target)
    # SOLIDWORKS can use the diameter as a fallback when the center is at the origin.
    if not distance and near(hypot(*bore.center), 0) and near(original, 2 * bore.radius):
        distance = 2 * radius
    fields.append((at, original, distance))
    return fields


def _rewrite_history(history, model, radii, stock_radius, depth, centers, cut_depth):
    stock_history = history[:model.sketch_at]
    stock_history = cylinder._history_fields(stock_history, read_names(stock_history), model.stock_owners,
                                              model.stock, stock_radius, depth)
    if not (near(stock_radius, model.stock.radius) and near(depth, model.stock.depth)):
        history = stock_history + history[model.sketch_at:]
    fields = []
    if model.blind_depth is not None:
        fields.extend((at, model.blind_depth.value, cut_depth) for at in model.blind_depth.offsets)
    for bore, radius, center in zip(model.bores, radii, centers, strict=True):
        fields.extend((bore.scalar + at, 2 * bore.radius, 2 * radius) for at in (0, *bore.display_offsets))
        if center != bore.center or (not any(center) and not near(radius, bore.radius)):
            fields.extend(_move_display_fields(history, bore, center, bore.display_offsets, radius))
        p = unpack_from("<2d", history, bore.point)
        for coordinate, (value, old, new) in enumerate(zip(p, bore.center, center, strict=True)):
            fields.append((bore.point + 8 * coordinate, value, new + (value - old) * radius / bore.radius))
    return set_words(history, fields)


def _ring_nodes(ps, graph, model):
    chain, ref = ps["linked_nodes"], ps["referenced_node"]
    bodies = [node for node in graph.nodes.values() if node.kind == 12]
    require(len(bodies) == 1 and graph.value(bodies[0], "body_type") == 1,
            "Expected one native solid body.")
    body, = bodies
    shell, = chain(graph, body, "shell", "next", 13)
    faces = list(chain(graph, shell, "face", "next", 14))
    edge_nodes = list(chain(graph, body, "edge", "next", 16))
    rings = len(model.bores) + 1
    blind = model.blind_depth
    floor_count = len(model.bores) if blind is not None else 0
    require(len(faces) == rings + 2 + floor_count and len(edge_nodes) == 2 * rings,
            "Unexpected native stock and hole topology.")
    surfaces = [ref(graph, face, "surface", {50, 51}) for face in faces]
    depth = model.stock.depth
    flat = [node for node in surfaces if node.kind == 50]
    cap_nodes = [node for node in flat if any(near(graph.value(node, "pvec")[2], z) for z in (0, depth))]
    planes = [graph.value(node, "pvec") for node in cap_nodes]
    require(len(planes) == 2 and all(abs(x) + abs(y) < 1e-12 for x, y, _ in planes)
            and len(flat) == floor_count + 2
            and all(near(p, q) for p, q in zip(sorted(x[2] for x in planes), (0, depth), strict=True)),
            "The saved end planes disagree with the stock.")
    walls = [node for node in surfaces if node.kind == 51]
    circles = [ref(graph, edge, "curve", {31}) for edge in edge_nodes]
    normals = [graph.value(node, "normal") for node in (*surfaces, *circles) if node.kind in (31, 50)]
    normals.extend(graph.value(node, "axis") for node in walls)
    require(all(near(x, 0) and near(y, 0) and near(abs(z), 1) for x, y, z in normals),
            "The hole boundaries must follow the stock axis.")
    groups = []
    floors = []
    contours = (((0, 0), model.stock.radius), *((bore.center, bore.radius) for bore in model.bores))
    for index, (offset, radius) in enumerate(contours):
        def at_center(node, field):
            x, y, _ = graph.value(node, field)
            return near(x, offset[0]) and near(y, offset[1]) and near(graph.value(node, "radius"), radius)

        wall, = [node for node in walls if at_center(node, "pvec")]
        rims = sorted((node for node in circles if at_center(node, "centre")),
                      key=lambda node: graph.value(node, "centre")[2])
        hole_depth = blind.value if index and blind is not None else depth
        require(len(rims) == 2 and all(near(graph.value(node, "radius"), radius) for node in (wall, *rims))
                and all(near(graph.value(node, "centre")[2], z) for node, z in zip(rims, (0, hole_depth), strict=True)),
                "Native hole boundaries disagree with their sketch circles.")
        if index and blind is not None:
            floor, = [node for node in flat if all(near(a, b) for a, b in
                      zip(graph.value(node, "pvec"), (*offset, hole_depth), strict=True))]
            face = ref(graph, floor, "owner", {14})
            loop = ref(graph, face, "loop", {15})
            fin = ref(graph, loop, "fin", {17})
            edge = ref(graph, fin, "edge", {16})
            require(not graph.value(loop, "next").target
                    and graph.value(fin, "forward").target == fin.identity.target
                    and graph.value(edge, "curve").target == rims[-1].identity.target,
                    "The blind floor is outside its circular rim.")
            floors.append(floor)
        groups.append((wall, *rims))
    require(len({node.identity.target for group in groups for node in group}) == 3 * rings,
            "A native boundary was assigned to more than one hole.")
    upper_cap, = [node for node in cap_nodes if near(graph.value(node, "pvec")[2], depth)]
    return groups, upper_cap, floors


def _rewrite_rollback(data, stock, radius, depth):
    """Update the typed stock surfaces carried by the native cut rollback."""
    fields = {}
    markers = list(re.finditer(rb"\x00\x01\x01[\x2b\x2d]", data))
    plane_without_radius = False
    for match in markers:
        at = match.end()
        if at + 80 > len(data):
            continue
        x, y, z, u, v, normal, *tail = unpack_from(">10d", data, at)
        if not all(near(value, 0) for value in (x, y, u, v)):
            continue
        if match[0][-1] == 0x2D:
            if not (near(z, stock.depth) and near(normal, -1) and near(tail[0], stock.radius)
                    and all(near(a, b) for a, b in zip(tail[1:], (-1, 0, 0), strict=True))):
                continue
            role, updates = "wall", ((at + 16, depth), (at + 48, radius))
        else:
            if not (near(normal, 1) and all(near(a, b) for a, b in zip(tail[:3], (1, 0, 0), strict=True))):
                continue
            if near(z, stock.depth):
                if near(tail[3], stock.radius):
                    role, updates = "far rim", ((at + 16, depth), (at + 72, radius))
                else:
                    role, updates = "far plane", ((at + 16, depth),)
                    plane_without_radius = near(tail[3], 0)
            elif near(z, 0) and near(tail[3], stock.radius):
                role, updates = "near rim", ((at + 72, radius),)
            else:
                continue
        require(role not in fields, "More than one native rollback record describes the stock surface.")
        fields[role] = updates
    # After some topology edits, SOLIDWORKS reuses the wall from the primary body.
    reuses_wall = len(markers) == 3 and plane_without_radius and tuple(fields) == ("far rim", "far plane", "near rim")
    require(set(fields) == {"wall", "near rim", "far rim", "far plane"} or reuses_wall,
            "The cut rollback does not contain the supported native stock surfaces.")
    updated = bytearray(data)
    for updates in fields.values():
        for at, value in updates:
            pack_into(">d", updated, at, value)
    return bytes(updated)


def _partition(data, model, radii, stock_radius, depth, centers, cut_depth, *, floor_selectors=None, repair_stale_trims=False,
               removed=(), added=()):
    _, ps = codecs()
    members = frames(data, variable=True)
    require(len(members) == 2, "Expected a main frame and a rollback frame.")
    stock_journal = len(members[1][2]) < (2800 if model.blind_depth is not None else 3000)
    _, boundary, solid = members[0]
    graph = ps["decode"](xt, solid)
    groups, upper_cap, floors = _ring_nodes(ps, graph, model)
    if stock_journal:
        from .blind_cut_reactivated_stock_journal import validate_retained_stock
        validate_retained_stock(members[1][2], model, graph, groups, upper_cap, floors)
        require(not removed and not added, "Changing contour count requires an active feature rollback.")
    seed = cut_producer(graph, groups[1][0], model.cut_id) if added else None
    floor_seed = cut_producer(graph, floors[0], model.cut_id) if added and floors else None
    if removed:
        excluded = []
        removed_floors = []
        for index, (bore, group) in enumerate(zip(model.bores, groups[1:], strict=True)):
            if bore.name in removed:
                wall, *rims = group
                rims.sort(key=lambda node: graph.value(node, "centre")[2])
                excluded.extend(node.identity.target for node in (wall, *rims))
                if floors:
                    removed_floors.append(floors[index])
        topology.remove(graph, excluded, model.stock.depth, match_center=not repair_stale_trims, floors=removed_floors)
    aliases = topology.trim_aliases(graph, [node.identity.target for group in groups for node in group[1:]
                                           if node.identity.target in graph.nodes],
                                   match_endpoint=not repair_stale_trims, match_center=not repair_stale_trims)
    old_centers = ((0, 0), *(bore.center for bore in model.bores))
    for group_index, (group, r, origin, target) in enumerate(
            zip(groups, (stock_radius, *radii), old_centers, ((0, 0), *centers), strict=True)):
        if group[0].identity.target not in graph.nodes:
            continue
        blind = group_index > 0 and model.blind_depth is not None
        old_top = model.blind_depth.value if blind else model.stock.depth
        new_top = cut_depth if blind else depth
        for node in group:
            if group_index or not near(stock_radius, model.stock.radius):
                graph.set_value(node, "radius", r)
            prop = "pvec" if node.kind == 51 else "centre"
            x, y, z = graph.value(node, prop)
            require(near(z, 0) or near(z, old_top), "A cut boundary moved off its ends.")
            new_z = new_top if not near(new_top, old_top) and near(z, old_top) else z
            if origin != target:
                x, y = target
            if origin != target or new_z != z:
                graph.set_value(node, prop, [x, y, new_z])
            for trim_id, _ in aliases.get(node.identity.target, ()):
                axis = graph.value(node, "x_axis")
                point = [x + axis[0] * r, y, new_z]
                for endpoint in ("point_1", "point_2"):
                    graph.set_value(graph.nodes[trim_id], endpoint, point)
        if blind and (origin != target or not near(old_top, new_top)):
            graph.set_value(floors[group_index - 1], "pvec", [*target, new_top])
    if not near(depth, model.stock.depth):
        graph.set_value(upper_cap, "pvec", [0., 0., depth])
    for contour_id, bore in enumerate(added, model.driver_count + 1):
        selector = floor_selectors[contour_id] if floor_selectors is not None else None
        append_cut_bore(graph, seed, depth, bore, contour_id, blind_depth=cut_depth, floor_seed=floor_seed,
                        floor_selector=selector)
    journal = data[boundary:]
    if not stock_journal and (not near(stock_radius, model.stock.radius) or not near(depth, model.stock.depth)):
        journal = frame(_rewrite_rollback(members[1][2], model.stock, stock_radius, depth))
    return frame(graph.encode(xt)) + journal


def _metadata(keywords, pmi, model, radii, length_format):
    at = keywords.find(b"<?xml ")
    require(at in (0, 1), "Unexpected native keyword framing.")
    root = fromstring(keywords[at:])
    require([(n.get("id"), n.get("Name")) for n in root.findall("Configuration")] == [("0", "Default")],
            "Expected the original Default configuration.")
    element, = [n for n in root.findall("Sketch") if n.get("id") == str(model.sketch_id)
                and n.get("Name") == model.labels[2]]
    require({n.get("Name") for n in element.findall("Dimension")} == {bore.name for bore in model.bores},
            "Unexpected indexed diameter roster.")
    unit, places = length_format
    pmi = bytearray(pmi)
    for bore, r in zip(model.bores, radii, strict=True):
        owner = re.compile(rb'<Sketch id="%d" [^>]*>(.*?)</Sketch>' % model.sketch_id)
        entry, = list(owner.finditer(keywords))
        rule = rb'<Dimension Name="%s">&lt;MOD-DIAM&gt;([0-9]+(?:\.[0-9]+)?)</Dimension>' % bore.name.encode()
        match, = list(re.finditer(rule, entry[1]))
        require(len(match[1].partition(b".")[2]) <= places
                and abs(float(match[1]) - 2 * bore.radius / unit) <= .5 * 10 ** -places + 1e-10,
                "The indexed diameter does not match its stored units.")
        if not near(bore.radius, r):
            start, end = (entry.start(1) + point for point in match.span(1))
            value = f"{2*r/unit:.{places}f}"
            keywords = keywords[:start] + (value.rstrip("0").rstrip(".") if places else value).encode() + keywords[end:]
        caption = (bore.name + "@" + model.labels[2]).encode()
        offset = caption_offset(pmi, caption, b"<MOD-DIAM><DIM>", b"Diameter", object_id=bore.pmi_id)
        require(near(unpack_from(">d", pmi, offset)[0], 2 * bore.radius), "The native PMI diameter does not agree.")
        pack_into(">d", pmi, offset, 2 * r)
    return keywords, bytes(pmi)


def _blind_annotations(keywords, pmi, source, depth, length_format):
    unit, places = length_format
    label = source.labels[-1].encode()
    before = source.blind_depth.value
    owner = rb'<Extrusion id="%d" Name="[^"]*"[^>]*><Dimension Name="D1">([0-9]+(?:\.[0-9]+)?)</Dimension></Extrusion>'
    matches = list(re.finditer(owner % source.cut_id, keywords))
    require(len(matches) == 1 and len(matches[0][1].partition(b".")[2]) <= places
            and abs(float(matches[0][1]) - before / unit) <= .5 * 10 ** -places + 1e-10,
            "The indexed blind depth disagrees with its decimal length format.")
    offset = caption_offset(pmi, b"D1@" + label, b"<DIM>", dimension_type=1)
    require(near(unpack_from(">d", pmi, offset)[0], before), "The native PMI blind depth disagrees.")
    if near(before, depth):
        return keywords, pmi
    begin, end = matches[0].span(1)
    text = f"{depth / unit:.{places}f}"
    if places:
        text = text.rstrip("0").rstrip(".")
    pmi = bytearray(pmi)
    pack_into(">d", pmi, offset, depth)
    return keywords[:begin] + text.encode("ascii") + keywords[end:], bytes(pmi)


def model(archive, tree):
    require(_VERSION_HISTORY in archive.streams and
            [name for name in archive.streams if name.endswith("-ResolvedFeatures")] == [HISTORY],
            "Expected a single native SOLIDWORKS 2024 modeling history.")
    return _history_model(tree, archive.streams[HISTORY].expanded)


def replacements(archive, source, radii, *, stock_size=None, centers=None, cut_depth=None, removed=(), added=()):
    before = source.stock.radius, source.stock.depth
    radius, depth = before if stock_size is None else stock_size
    removed = set(removed)
    require(removed <= {bore.name for bore in source.bores}, "A removed diameter does not belong to this native cut.")
    require(not (source.suppressed and (removed or added)),
            "Changing the contour count of a suppressed native blind cut is not supported.")
    if source.blind_depth is None:
        require(cut_depth is None, "A through-all cut has no fixed depth.")
    else:
        cut_depth = source.blind_depth.value if cut_depth is None else cut_depth
    retained = tuple(bore for bore in source.bores if bore.name not in removed)
    centers = tuple(bore.center for bore in retained) if centers is None else centers
    names = {bore.name for bore in added}
    require(len(names) == len(added) and names.isdisjoint(bore.name for bore in retained)
            and all(re.fullmatch(r"D[1-9][0-9]{0,4}", name) for name in names),
            "New circular contours must have distinct native diameter names.")
    _validate_geometry((*centers, *(bore.center for bore in added)), (*radii, *(bore.radius for bore in added)),
                       radius, depth, cut_depth=cut_depth)
    targets = {bore.name: (r, center) for bore, r, center in zip(retained, radii, centers, strict=True)}
    radii, centers = zip(*(targets.get(bore.name, (bore.radius, bore.center)) for bore in source.bores), strict=True)
    streams = {name: stream.expanded for name, stream in archive.streams.items()}
    config = streams[CONFIG]
    classes = read_classes(config)
    display = cylinder._length_format(config, classes)
    keyword, pmi = cylinder._annotations(streams[KEYWORDS], streams[PMI], source.stock_owners,
                                         source.stock, radius, depth, display)
    keyword, pmi = _metadata(keyword, pmi, source, radii, display)
    if source.blind_depth is not None:
        keyword, pmi = _blind_annotations(keyword, pmi, source, cut_depth, display)
    history = _rewrite_history(streams[HISTORY], source, radii, radius, depth, centers, cut_depth)
    header = streams[HEADER]
    require(header == streams["Header2"], "The native model header copies differ.")
    if removed:
        keyword, pmi = annotations_after_removal(keyword, pmi, source, removed)
    floor_selectors = None
    if added:
        slot = allocator_slot(header)
        next_object_id, = unpack_from("<I", header, slot)
        history, reserved, floor_selectors = history_after_addition(history, source, added, next_object_id)
        header = header[:slot] + pack("<I", reserved) + header[slot + 4:]
        annotation_slot = annotation_allocator_slot(config, classes)
        next_annotation, = unpack_from("<I", config, annotation_slot)
        expected = 11 + source.driver_count
        require(11 <= next_annotation <= expected, "The native annotation allocator reserves other IDs.")
        config = config[:annotation_slot] + pack("<I", expected + len(added)) + config[annotation_slot + 4:]
        keyword, pmi = annotations_after_addition(keyword, pmi, source, added, display,
                                                   sha256(archive.data).hexdigest())
    if removed:
        history, compact_links = history_after_removal(history, source, removed)
        if compact_links is not None:
            floor_selectors = compact_links
    box = cylinder._envelope(*before)
    new_box = cylinder._envelope(radius, depth)
    updated_header = write_bounds(header, (len(header) - 160,), box, new_box)
    partition = streams[PARTITION]
    if source.suppressed:
        partition = cylinder.resized_partition(partition, source.stock, radius, depth)
    else:
        partition = _partition(partition, source, radii, radius, depth, centers, cut_depth,
                               floor_selectors=floor_selectors,
                               repair_stale_trims=native_archive_cache.DISPLAY not in archive.streams,
                               removed=removed, added=added)
    changed = {
        HISTORY: history,
        PARTITION: partition,
        KEYWORDS: keyword,
        PMI: pmi,
    }
    if near(radius, before[0]) and near(depth, before[1]):
        if added:
            changed.update({HEADER: updated_header, "Header2": updated_header, CONFIG: config})
        return changed
    return {**changed,
        HEADER: updated_header,
        "Header2": updated_header,
        CONFIG: write_bounds(config, (at + 52 for at, name in classes if name == "moTransRefPlaneData_c"),
                             box, new_box),
        LIGHTWEIGHT: write_bounds(streams[LIGHTWEIGHT], (4,), box, new_box),
    }


def rewrite(archive, source, radii, *, stock_size=None, centers=None, cut_depth=None, removed=(), added=()):
    changes = replacements(archive, source, radii, stock_size=stock_size, centers=centers,
                           cut_depth=cut_depth, removed=removed, added=added)
    before = source.stock.radius, source.stock.depth
    if not removed and not added and (centers is None or all(
            center == bore.center for center, bore in zip(centers, source.bores, strict=True))) and (
            stock_size is None or all(near(a, b) for a, b in zip(before, stock_size, strict=True))) and all(
            bore.radius == r for bore, r in zip(source.bores, radii, strict=True)) and (
            cut_depth is None or near(cut_depth, source.blind_depth.value)):
        return archive.data
    codec, _ = codecs()
    edited = codec["rewrite_archive"](archive, changes, relocate=True)
    return native_archive_cache.omit_display(codec, codec["parse_archive"](edited))
