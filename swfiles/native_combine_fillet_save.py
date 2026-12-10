# SPDX-License-Identifier: LGPL-2.1-or-later
"""Edit a stock-corner fillet and the operation and inputs of its Combine."""

from dataclasses import dataclass, replace
from functools import lru_cache, partial
from hashlib import sha256
from io import BytesIO
import json
from math import isfinite
from pathlib import Path
import re
from struct import error as StructError, pack_into, unpack_from
from zipfile import ZipFile

from . import native_body_combine_save as combine
from .native_archive_cache import DISPLAY, omit_display
from .native_counterbore_pmi import caption_offset
from .sldtree.archive import read_names
from .sldtree.body_combine import FILLET_NAME, corner_fillet

MARKER = "FreeWorksNativeCombineFillet"
_RADIUS_INDEX = re.compile(
    rb'(<Feature id="43" Name="Stock corner fillet" Type="Fillet"><Dimension Name="D1">R)'
    rb'([0-9]+(?:\.[0-9]+)?)(</Dimension></Feature>)')
_RADIUS_WORDS = (0, 279, 513, 537, 985, 1892)
_MODES = {"Add": 12, "Subtract": 9}
_DEPTH_NODES = {"Add": ((7, 12, 5), (4, 8, 5)), "Subtract": ((7, 12, 5), (0, 1, 2))}
_FIXED_LINE_ORIGINS = {"Add": ({171}, {174}), "Subtract": ({287}, {174, 285})}
_TRANSITION_RECORDS = Path(__file__).with_name("native_trial") / "combine-fillet-transition-records.zip"
_TRANSITION_HASH = "b3da60f0fd6aca00f39af90f051ba3afe90c566a5ceac6f97337fbaa23a43feb"
# In the measured layouts, ModelStamps starts with the operand-reference
# origin. Both switched results must carry references from that origin.
_TRANSITION_ORIGINS = {"201f0f6b": "Add", "241f0f6b": "Subtract"}
_TRANSITION_EDGES = {
    "c20c42e942d3545350fa5470bd8b1b464922605f72ab70b071800cc6fffd2fb9",
    "3316674d3381bf7d2fd30288b554195086e2133b8bc104b08b6c547f52120160",
}
_ROLLBACK_DEPTH_LAYOUTS = {
    # Moving the rollback bar past Combine adds its geometry ahead of both
    # original operand records. The operand fields retain their local offsets.
    ("Add", 19613): ((4086, 4651, 4763, 4835, 4903, 4947, 5221, 5418), 6579, 981),
    ("Add", 20293): ((4926, 5447, 5519, 5591, 5659, 5703, 5933, 6098), 7259, 1661),
    ("Subtract", 18949): ((4435, 4547, 4615, 4659, 4893, 5090), 6251, 653),
    ("Subtract", 19273): ((4907, 4979, 5047, 5091, 5285, 5414), 6575, 977),
}
# The unfilleted result precedes two intact rectangular operands. These
# offsets identify its edge/plane points and the early stock-origin copies.
_ROLLBACK_OUTLINE_LAYOUTS = {
    ("Add", 19613): (
        ((3805, 4819, 4887, 4931, 5161), (4070,), (4635, 5093, 5205, 5402)),
        ((5213,), (3813, 4755, 4939), (4643, 4827, 4895, 5101, 5169, 5410))),
    ("Add", 20293): (
        ((4673, 5575, 5643, 5687, 5873), (4910,), (5431, 5805, 5917, 6082)),
        ((5925,), (4681, 5511, 5695), (5439, 5583, 5651, 5813, 5881, 6090))),
    ("Subtract", 18949): (
        ((3523, 4531, 4599, 4833), (3788, 4643), (4419, 4765, 4877, 5074)),
        ((4651, 4885), (3531,), (4427, 4539, 4607, 4773, 4841, 5082))),
    ("Subtract", 19273): (
        ((4031, 4963, 5031, 5225), (4292, 5075), (4891, 5157, 5269, 5398)),
        ((5083, 5277), (4039,), (4899, 4971, 5039, 5165, 5233, 5406))),
}
_STOCK_ORIGIN_COPIES = ((539, 608, 791), (547, 616, 799))


@dataclass(frozen=True)
class _Fillet:
    radius: float
    driver: int
    caption: int
    stock: tuple[float, float]
    depths: tuple[float, float]
    mode: str
    boundary: int
    outline: tuple[tuple[float, float], ...]
    inset: tuple[float, float]


def _dimensions(origin, inset, radius):
    limit = min(b - a for a, b in zip(origin, inset, strict=True))
    combine.require(isfinite(radius) and 0. < radius < limit,
                    "Keep the fillet inside the unshared stock corner")


def _history_values(info):
    radius, depth = info.radius, info.depths[0]
    cx, cy = (value + radius for value in info.stock)
    words = [(offset, radius) for offset in _RADIUS_WORDS]
    words.extend(((1017, -radius), (31, cx), (55, cx), (180, cx), (39, cy), (63, cy), (188, -cy),
                  (47, depth), (71, depth), (196, depth)))
    return [(info.driver + offset, value) for offset, value in words]


def _history_edits(info, target):
    before = _history_values(info)
    after = _history_values(target)
    return [(offset, previous, target) for (offset, previous), (_, target) in zip(before, after, strict=True)]


def _read(streams):
    history = streams[combine.HISTORY]
    feature = corner_fillet(history, read_names(history))
    combine.require(feature is not None, "The native constant fillet history does not match")
    boundary, scalar = feature
    upstream = history[:boundary] + bytes(4)
    roles, rows, depths, selection = combine._history_records(upstream)
    combine.require(selection[0] in _MODES and selection[1:] == (101, 102) and combine._free_stock(roles),
                    "Use the measured Add or stock-retained Subtract with a free stock outline")
    stock = combine._read_stock(upstream, roles)
    inset = combine._read_inset(upstream, roles)
    outline = tuple(combine._read_sketch_edges(upstream, roles, rows, axis, inset, stock) for axis in range(2))
    _dimensions(stock, inset, scalar.value)
    caption = caption_offset(streams[combine.PMI], b"D1@Stock corner fillet", b"R<DIM>", b"Radial", dimension_type=1)
    combine.require(combine.near(unpack_from(">d", streams[combine.PMI], caption)[0], scalar.value),
                    "The native fillet caption does not match its radius")
    keywords = list(_RADIUS_INDEX.finditer(streams[combine.KEYWORDS]))
    combine.require(len(keywords) == 1 and abs(float(keywords[0][2]) - scalar.value / .0254) < .005000001,
                    "The native keyword radius does not match its feature")
    info = _Fillet(scalar.value, scalar.offset, caption, stock, depths, selection[0], boundary, outline, inset)
    for offset, previous in _history_values(info):
        combine.require(combine.near(unpack_from("<d", history, offset)[0], previous),
                        "The fillet radius copies or upper-circle center do not match")
    return info


def _rollback_depths(raw, mode, old, new):
    layout = _ROLLBACK_DEPTH_LAYOUTS.get((mode, len(raw)))
    combine.require(layout is not None, "The Combine fillet rollback layout does not support a depth edit")
    early, stock_offset, insert_offset = layout
    # With a downstream fillet, both operand bodies use the expanded
    # stock-body record format from the terminal Combine layout.
    fields = combine._ROLLBACK_DEPTHS[0]
    stock = (555, 624, *early, *(offset + stock_offset for offset in fields))
    insert = tuple(offset + insert_offset for offset in fields)
    patched = bytearray(raw)
    combine._move_rollback_coordinates(raw, patched, (stock, insert), old, new)
    return patched


def _coordinates(info, axis):
    return (*info.outline[axis], info.inset[axis], info.stock[axis])


def _rollback_outlines(raw, info, target):
    key = info.mode, len(raw)
    layout = _ROLLBACK_OUTLINE_LAYOUTS.get(key)
    combine.require(layout is not None, "The Combine fillet rollback layout does not support sketch edits")
    _, stock_offset, insert_offset = _ROLLBACK_DEPTH_LAYOUTS[key]
    patched = bytearray(raw)
    for axis, (stock_upper, insert_lower, stock_lower) in enumerate(layout):
        upper = combine._ROLLBACK_EDGE_FIELDS[axis][0]
        lower = combine._REVERSED_ROLLBACK_INSERT_START[axis]
        offsets = (
            (*stock_upper, *(point + stock_offset for point in upper)),
            tuple(point + insert_offset for point in upper),
            (*insert_lower, *(point + insert_offset for point in lower)),
            (*_STOCK_ORIGIN_COPIES[axis], *stock_lower, *(point + stock_offset for point in lower)),
        )
        combine._move_rollback_coordinates(raw, patched, offsets, _coordinates(info, axis),
                                           _coordinates(target, axis))
    return patched


def _zero_axis_supports(graph, info, axis):
    """Exclude the reference planes and line origins fixed at global zero."""
    supports = set()
    fixed = set()
    expected = _FIXED_LINE_ORIGINS[info.mode][axis]
    for node in graph.nodes.values():
        if node.kind not in combine._POINT_KINDS:
            continue
        point = graph.value(node, "pvec")
        if node.kind == 50 and combine.near(abs(graph.value(node, "normal")[2]), 1.):
            continue
        if node.kind == 30:
            identity = graph.value(node, "node_id")
            if identity in expected:
                combine.require(identity not in fixed and combine.near(point[axis], 0.)
                                and combine.near(point[1 - axis], info.inset[1 - axis])
                                and combine.near(abs(graph.value(node, "direction")[axis]), 1.),
                                "A fixed fillet line origin disagrees with the native Combine")
                fixed.add(identity)
                continue
        supports.add(node.identity.target)
    combine.require(fixed == expected, "The native Combine fillet has unrecognized fixed line origins")
    return supports


def _partition(xt, codec, raw, info, target):
    records = combine.frames(raw, variable=True)
    combine.require(len(records) == 2, "Expected the native solid and its rollback frame")
    primary, rollback = (entry[2] for entry in records)
    graph = codec["decode"](xt, primary)
    combine.require(graph.encode(xt) == primary and sum(node.kind == 12 for node in graph.nodes.values()) == 1
                    and sum(node.kind == 14 for node in graph.nodes.values()) == _MODES[info.mode],
                    "Unexpected body topology after the native fillet")
    tangent = tuple(value + info.radius for value in info.stock)
    center = tuple(value + target.radius for value in target.stock)
    supports = [node for node in graph.nodes.values() if node.kind in (31, 51)]
    cylinder_count = 0
    heights = []
    stock_depth = info.depths[0]
    for node in supports:
        cylinder = node.kind == 51
        location = "pvec" if cylinder else "centre"
        axis = graph.value(node, "axis" if cylinder else "normal")
        x, y, z = graph.value(node, location)
        combine.require(combine.near(x, tangent[0]) and combine.near(y, tangent[1])
                        and combine.near(graph.value(node, "radius"), info.radius)
                        and combine.near(abs(axis[2]), 1.) and (not cylinder or combine.near(z, stock_depth)),
                        "The native curved surfaces do not belong to the stock fillet")
        cylinder_count += cylinder
        if not cylinder:
            heights.append(z)
        new_z = target.depths[0] if target.depths[0] != stock_depth and combine.near(z, stock_depth) else z
        graph.set_value(node, location, [*center, new_z])
        graph.set_value(node, "radius", target.radius)
    combine.require(cylinder_count == 1 and len(heights) == 2 and
                    all(combine.near(a, b) for a, b in zip(sorted(heights), (0., stock_depth), strict=True)),
                    "Expected one cylindrical fillet with two circular rims")
    tangents = []
    for axis in (0, 1):
        matches = [node for node in graph.nodes.values() if node.kind in (29, 30)
                   and combine.near(graph.value(node, "pvec")[axis], tangent[axis])
                   and combine.near(graph.value(node, "pvec")[1 - axis], info.stock[1 - axis])]
        combine.require([sum(node.kind == kind for node in matches) for kind in (29, 30)] == [2, 1],
                        "Expected two fillet endpoints and their vertical tangent")
        for node in matches:
            point = graph.value(node, "pvec")
            combine.require(any(combine.near(point[2], z) for z in (0., stock_depth))
                            and (node.kind == 29 or combine.near(abs(graph.value(node, "direction")[2]), 1.)),
                            "The fillet tangent or endpoint changed")
        tangents.append(matches)
    selection = info.mode, 101, 102
    zero_supports = {
        axis: _zero_axis_supports(graph, info, axis)
        for axis in (0, 1) if any(combine.near(value, 0.) for value in (*_coordinates(info, axis), tangent[axis]))
    }
    xy_changed = False
    for axis, matches in enumerate(tangents):
        before, after = _coordinates(info, axis), _coordinates(target, axis)
        if before != after:
            xy_changed = True
            outer = combine._OUTER_EDGE_NODES
            counts = (outer, outer if info.mode == "Add" else (0, 0, 0),
                      combine._INSERT_START_NODES[selection][axis], combine._STOCK_START_NODES[selection][axis],
                      (2, 1, 0))
            old, new = (*before, tangent[axis]), (*after, center[axis])
            if axis in zero_supports:
                order = sorted(range(len(old)), key=lambda index: combine.near(old[index], 0.))
                old, new, counts = (tuple(values[index] for index in order) for values in (old, new, counts))
            combine._move_partition_coordinates(graph, axis, old, new, counts, zero_supports.get(axis))
        else:
            for node in matches:
                point = list(graph.value(node, "pvec"))
                point[axis] = center[axis]
                graph.set_value(node, "pvec", point)
    if xy_changed:
        rollback = _rollback_outlines(rollback, info, target)
    if target.depths != info.depths:
        combine._move_partition_coordinates(graph, 2, info.depths, target.depths, _DEPTH_NODES[info.mode])
        rollback = _rollback_depths(rollback, info.mode, info.depths, target.depths)
    encoded = graph.encode(xt)
    combine.require(codec["decode"](xt, encoded).nodes == graph.nodes, "The native fillet solid failed readback")
    return combine.frame(encoded) + combine.frame(rollback)


def _transition_origin(streams, info):
    stamps = streams.get("ModelStamps", b"")
    if len(stamps) != 12 or streams.get(combine.LIGHTWEIGHT, b"")[:4] != stamps[4:8]:
        return None
    lineage = stamps[:4].hex()
    owner = info.driver - 1543
    fingerprint = sha256(streams[combine.HISTORY][owner + 571:owner + 763]).hexdigest()
    if lineage in _TRANSITION_ORIGINS and fingerprint in _TRANSITION_EDGES:
        return lineage
    return None


@lru_cache(maxsize=4)
def _transition_records(origin, mode):
    payload = _TRANSITION_RECORDS.read_bytes()
    combine.require(sha256(payload).hexdigest() == _TRANSITION_HASH,
                    "The packaged filleted Combine transition records failed their integrity check")
    with ZipFile(BytesIO(payload)) as bundle:
        return tuple(bundle.read(f"{origin}/{mode}/{name}.bin") for name in
                     ("history", "partition", "lightweight"))


def _switch_mode(xt, codec, streams, history, roles, info, target):
    origin = _transition_origin(streams, info)
    combine.require(origin is not None, "This filleted Combine source has no verified operation transition")
    suffix, partition, lightweight = _transition_records(origin, target.mode)
    # These records are paired from the same native result, with a relative
    # fillet driver offset and the rectangular seed dimensions.
    seed = _Fillet(.00175, 3218, 0, combine._STOCK_SEED, combine._SEED_DEPTHS,
                   target.mode, 1661, combine._ORIGINAL_EDGES, combine._INSERT_ORIGIN)
    updated = replace(seed, radius=target.radius, depths=target.depths, stock=target.stock)
    suffix = combine.set_words(suffix, _history_edits(seed, updated))
    history = combine._align_stock_reference_record(history, roles[4].offset)
    if target.mode != _TRANSITION_ORIGINS[origin]:
        field = roles[4].offset + 185
        history = history[:field] + b"\x3c" + history[field + 1:]
    history = history[:roles[-1].offset] + suffix
    partition = _partition(xt, codec, partition, seed, target)
    source_view = streams[combine.LIGHTWEIGHT]
    combine.require(len(lightweight) == len(source_view) - 4, "The native Combine lightweight layout changed")
    return history, partition, source_view[:4] + lightweight, seed


def _bounds(info):
    return combine._bounds(combine._LAYOUTS[info.mode, 101, 102], info.depths, info.outline, info.inset, info.stock)


def rewrite(data, radius, *, depths=None, outline=None, inset=None, stock=None, mode=None):
    from .sw2fc import xt

    archive, geometry = combine.codecs()
    parse = archive["parse_archive"]
    original = parse(data)
    streams = {name: entry.expanded for name, entry in original.streams.items()}
    combine.require({name for name in streams if name.endswith("-ResolvedFeatures")} == {combine.HISTORY},
                    "Expected one measured SOLIDWORKS configuration")
    info = _read(streams)
    depths = info.depths if depths is None else depths
    outline = info.outline if outline is None else outline
    inset = info.inset if inset is None else inset
    stock = info.stock if stock is None else stock
    mode = info.mode if mode is None else mode
    combine.require(mode in _MODES, "Use Combine Add or Subtract with the stock retained")
    combine._check_depths(depths)
    _dimensions(stock, inset, radius)
    for axis, values in enumerate(outline):
        combine._check_sketch_edges(axis, values, inset, stock)
    xy_changed = (outline, inset, stock) != (info.outline, info.inset, info.stock)
    mode_changed = mode != info.mode
    depth_changed = depths != info.depths
    if combine.near(radius, info.radius) and not (xy_changed or mode_changed or depth_changed):
        return data
    target = replace(info, radius=radius, depths=depths, stock=stock, inset=inset, outline=outline, mode=mode)
    pmi = bytearray(streams[combine.PMI])
    pack_into(">d", pmi, info.caption, radius)
    changes = {
        combine.PMI: bytes(pmi),
        combine.KEYWORDS: _RADIUS_INDEX.sub(
            lambda row: row[1] + f"{radius/.0254:.2f}".encode("ascii") + row[3], streams[combine.KEYWORDS]),
    }
    history = streams[combine.HISTORY]
    before, after = _bounds(info), _bounds(target)
    if xy_changed or depth_changed or mode_changed:
        roles, rows, _, selection = combine._history_records(history[:info.boundary] + bytes(4))
        if depth_changed or mode_changed:
            initial = combine._LAYOUTS[selection]
            result = combine._LAYOUTS[mode, 101, 102]
            history = combine._write_history(history, roles, rows, info.depths, depths, initial.upper_pad,
                                             target_upper_pad=result.upper_pad)
        if xy_changed:
            for axis, (old, new) in enumerate(zip(info.outline, outline, strict=True)):
                history = combine._write_outline_history(history, roles, rows, axis, old, new)
            history = combine._write_corner(history, roles[3].offset, combine._STOCK_START_FIELDS, info.stock, stock)
            history = combine._write_corner(history, roles[5].offset, combine._INSERT_START_FIELDS, info.inset, inset)
        if xy_changed or mode_changed:
            history = combine._write_outline_centers(history, roles, before, after)
    if mode_changed:
        history, partition, lightweight, seed = _switch_mode(xt, geometry, streams, history, roles, info, target)
        lightweight_before = _bounds(seed)
    else:
        history = combine.set_words(history, _history_edits(info, target))
        partition = _partition(xt, geometry, streams[combine.PARTITION], info, target)
        lightweight, lightweight_before = streams[combine.LIGHTWEIGHT], before
    changes[combine.HISTORY] = history
    changes[combine.PARTITION] = partition
    if depth_changed:
        changes[combine.KEYWORDS], changes[combine.PMI] = combine._write_annotations(
            changes[combine.KEYWORDS], changes[combine.PMI], info.depths, depths)
    if xy_changed or depth_changed or mode_changed:
        config = streams[combine.CONFIG]
        slots = (entry.end() for entry in combine._CONFIG_BOX.finditer(config) if entry.end() + 80 <= len(config))
        changes[combine.CONFIG] = combine.write_bounds(config, slots, before, after)
        changes[combine.LIGHTWEIGHT] = combine.write_bounds(lightweight, (4,), lightweight_before, after)
        for name in (combine.HEADER, "Header2"):
            header = streams[name]
            changes[name] = combine.write_bounds(header, (len(header) - 160,), before, after)
    result = omit_display(archive, parse(archive["rewrite_archive"](original, changes, relocate=True)))
    checked = {key: entry.expanded for key, entry in parse(result).streams.items()}
    expected = streams | changes
    expected.pop(DISPLAY, None)
    observed = _read(checked)
    combine.require(checked == expected and observed.mode == mode and combine.near(observed.radius, radius)
                    and observed.depths == depths
                    and (observed.outline, observed.inset, observed.stock) == (outline, inset, stock),
                    "The native Combine fillet failed archive readback")
    return result


def _model(doc, body, *, allow_depths=False, allow_outlines=False, allow_mode=False):
    from .body_combine import BodyCombine, stock_corner_edge
    from .native_ujoint_bundle import _model_state

    fillet = body.Tip
    combine.require(fillet is not None and fillet.TypeId == "PartDesign::Fillet" and fillet.Label == FILLET_NAME,
                    "Keep the original fillet after Combine")
    base, edges = fillet.Base
    combine.require(isinstance(getattr(base, "Proxy", None), BodyCombine) and base.Operation in _MODES
                    and base.BaseFeature.Label == "Stock pad" and base.Tool.Label == "Insert pad"
                    and fillet.BaseFeature == base and edges == [stock_corner_edge(base.BaseFeature, base.Shape)],
                    "Keep the original full-height vertical stock corner selected")
    # FCStd restore regenerates upstream shape caches. The sketches,
    # features, dimensions and links are still checked through their inputs.
    editable = {obj.Name: {"Shape"} for obj in (body, *body.Group)}
    editable[fillet.Name].add("Radius")
    if allow_mode:
        editable[base.Name].add("Operation")
        # The checked corner remains fixed but its transient EdgeN changes
        # when a boolean operation returns a different boundary.
        editable[fillet.Name].add("Base")
    pads = base.BaseFeature, base.Tool
    for pad in pads:
        editable[pad.Name].add("AddSubShape")
        if allow_depths:
            editable[pad.Name].add("Length")
    depths = tuple(pad.Length.Value / 1000 for pad in pads)
    combine._check_depths(depths)
    outline = inset = stock = None
    normalizers = {}
    if allow_outlines:
        boxes = tuple(pad.Shape.BoundBox for pad in pads)
        outline = tuple(tuple(round(getattr(box, bound) / 1000, 12) for box in boxes)
                        for bound in ("XMax", "YMax"))
        stock, inset = (tuple(round(getattr(box, bound) / 1000, 12) for bound in ("XMin", "YMin"))
                        for box in boxes)
        for axis, values in enumerate(outline):
            combine._check_sketch_edges(axis, values, inset, stock)
        combine._check_rectangular_inputs(pads, depths, outline, inset, stock)
        normalizers = {
            pad.Profile[0].Name: partial(
                combine._normalize_sketch_edges, coordinates=tuple(axis[index] * 1000 for axis in outline),
                inset=tuple(value * 1000 for value in corner))
            for index, (pad, corner) in enumerate(zip(pads, (stock, inset), strict=True))
        }
    state = _model_state(doc, editable_properties=editable, restored_grid=True, stable_object_order=True,
                         property_normalizers=normalizers)
    return state, fillet.Radius.Value / 1000, depths, outline, inset, stock, base.Operation


def remember(doc, body, source):
    try:
        data = Path(source).read_bytes()
        parse = combine.codecs()[0]["parse_archive"]
        streams = {key: record.expanded for key, record in parse(data).streams.items()}
        info = _read(streams)
        records = combine.frames(streams[combine.PARTITION], variable=True)
        allow_depths = len(records) == 2
        allow_outlines = False
        if allow_depths:
            try:
                _rollback_depths(records[1][2], info.mode, info.depths, info.depths)
            except ValueError:
                allow_depths = False
            else:
                try:
                    _rollback_outlines(records[1][2], info, info)
                except ValueError:
                    pass
                else:
                    allow_outlines = True
        allow_mode = allow_outlines and _transition_origin(streams, info) is not None
        state, radius, depths, outline, inset, stock, mode = _model(
            doc, body, allow_depths=allow_depths, allow_outlines=allow_outlines, allow_mode=allow_mode)
        if allow_outlines and not all(combine.near(a, b) for a, b in zip(
            (*outline[0], *outline[1], *inset, *stock),
            (*info.outline[0], *info.outline[1], *info.inset, *info.stock), strict=True
        )):
            return
        if mode != info.mode or not combine.near(radius, info.radius) or not all(
            combine.near(actual, expected) for actual, expected in zip(depths, info.depths, strict=True)
        ):
            return
    except (AttributeError, KeyError, OSError, StructError, TypeError, ValueError):
        return
    without_fillet = None
    if allow_outlines:
        try:
            without_fillet, *_ = combine._live(doc, body, outline_axes=2, inset_edits=True, stock_edits=True,
                                                appended_fillet=body.Tip)
        except (AttributeError, KeyError, TypeError, ValueError):
            pass
    doc.Meta = {**doc.Meta, MARKER: json.dumps(
        {"source": sha256(data).hexdigest(), "model": state,
         "allow_depths": allow_depths, "allow_outlines": allow_outlines, "allow_mode": allow_mode,
         "without_fillet": without_fillet})}


def write(doc, body, source, target):
    stamp = json.loads(doc.Meta[MARKER])
    data = source.read_bytes()
    combine.require(sha256(data).hexdigest() == stamp["source"], "The native Combine source changed after Open")
    allow_depths = stamp.get("allow_depths", False)
    allow_outlines = stamp.get("allow_outlines", False)
    allow_mode = stamp.get("allow_mode", False)
    state, radius, depths, outline, inset, stock, mode = _model(
        doc, body, allow_depths=allow_depths, allow_outlines=allow_outlines, allow_mode=allow_mode)
    if allow_mode:
        scope = "Edit the rectangular outlines, extrusion depths, Combine operation and fillet radius"
    elif allow_outlines:
        scope = "Edit the rectangular outlines, extrusion depths and fillet radius"
    else:
        scope = "Edit the two extrusion depths and the fillet radius" if allow_depths else "Edit the fillet radius"
    combine.require(state == stamp["model"], scope + " while keeping the original feature inputs")
    payload = rewrite(data, radius, depths=depths if allow_depths else None, outline=outline, inset=inset, stock=stock,
                      mode=mode if allow_mode else None)
    with target.open("xb") as output:
        output.write(payload)
    verify_saved(body, target, radius, depths, mode=mode)
    combine.require(source.read_bytes() == data, "The native Combine source changed during Save As")


def verify_saved(body, target, radius, depths, *, mode):
    from .body_transform import matches_solid
    from .part import exact_bodies, reference_shape
    from .sldtree import read_tree

    tree = read_tree(str(target))
    saved_depths = tuple(f["depth"] / 1000 for f in tree["features"] if f.get("kind") == "separate_body_pad") if tree else ()
    operations = [f["operation"] for f in tree["features"] if f.get("kind") == "body_combine"] if tree else []
    combine.require(tree and tree.get("native_combine_fillet") and
                    combine.near(tree["features"][-1]["radius"] / 1000, radius) and
                    len(saved_depths) == 2 and all(combine.near(a, b) for a, b in zip(saved_depths, depths, strict=True)) and
                    operations == [mode] and
                    matches_solid(body.Shape, reference_shape(exact_bodies(str(target), use_bridge=False))),
                    "The staged native fillet differs from the editable part")
