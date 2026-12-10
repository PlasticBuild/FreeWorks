# SPDX-License-Identifier: LGPL-2.1-or-later
"""Preserve rectangular blind-pocket histories through edits to their blind depths."""
from collections import Counter
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
from math import isclose, isfinite
import re
from struct import error as StructError, pack_into, unpack_from
from xml.etree.ElementTree import ParseError, fromstring

from . import corner_pocket_dual_depth, native_archive_cache
from . import native_corner_pocket_sketch as sketch_edit
from .native_body_position import CONFIG, HISTORY, KEYWORDS, PARTITION, codecs, read_source, require
from .native_corner_pocket_journal import require_stock_rollback
from .native_counterbore_pmi import PMI, caption_offset
from .native_cylinder_2022_parasolid import split_partition
from .native_cylinder_2024_records import _length_format
from .native_full_revolve_topology import reference, value
from .native_linear_grid_attribution import face_identity, producer
from .native_patterned_cut_radius_rollback import frame
from .native_ujoint_bundle import _model_state
from .part_save_version import format_from_streams
from .sldtree import read_tree
from .sldtree.archive import read_classes, read_names, read_scalars
from .sw2fc import xt


MARKER = "FreeWorksNativeCornerPocket"
_STATE = "FreeWorksNativeCornerPocketState"
_XY_STATE = "FreeWorksNativeCornerPocketSketchState"
_STOCK_STATE = "FreeWorksNativeCornerPocketStockDepthState"
_SCHEMAS = {14000: "SCH_3201255_32001_13006", 17000: "SCH_3501256_35102_13006"}


def _candidate(tree):
    features = [f for f in tree["features"] if f.get("kind") != "plane"]
    if len(features) != 4 or tree.get("errors"):
        return None
    stock, pad, profile, pocket = features
    if ([f.get("type") for f in features] != ["ProfileFeature", "Extrusion", "ProfileFeature", "Cut"]
            or pad.get("operation") != "join" or pocket.get("operation") != "cut"
            or pad.get("end") != "blind" or not pad.get("both_directions")
            or pocket.get("end") != "blind" or pad.get("parents") != [stock["name"]]
            or pocket.get("parents") != [profile["name"]]
            or any(s.get("parents") != ["Front Plane"] or len(s.get("sketch", {}).get("segments", [])) != 4
                   for s in (stock, profile))
            or any(f.get(k) for f in features for k in ("suppressed", "draft", "thin", "flip_side_to_cut"))):
        return None
    return pocket


def _depth_fields(history, name, version):
    names = read_names(history)
    owner, = (n for n in names if n.value == name and n.object_id is not None)
    lookup = {n.offset: n.value for n in names}
    rows = [s for s in read_scalars(history, names, sw_version=version) if s.name_offset > owner.offset]
    require([lookup[r.name_offset] for r in rows] in (["D1"], ["D1", "D2"]), "Unexpected terminal pocket dimensions")
    r = rows[0]
    position = r.offset
    depth = r.value
    require(0 <= position <= len(history) - 591, "Truncated terminal cut dimension")
    limit = unpack_from("<d", history, position + 71)[0]
    require(isfinite(depth) and depth > 0 and abs(limit) == depth, "Cut limits disagree")
    fields = [(0, depth), (71, limit), (397, -limit), (421, -limit), (559, depth), (583, depth)]
    for offset, expected in fields:
        require(unpack_from("<d", history, position + offset)[0] == expected, "Unknown cut dimension cache")
    return owner, position, fields


def _geometry(blob, feature_id, limits, schema):
    graph = codecs()[1]["decode"](xt, blob)
    require(graph.schema_name == schema and graph.encode(xt) == blob,
            "Unsupported original geometry encoding")
    count = Counter(n.kind for n in graph.nodes.values())
    require((count[12], count[14], count[16], count[18], count[29], count[50]) == (1, 10, 24, 16, 16, 10),
            "Unknown rectangular stock and pocket topology")
    paths = {}
    for face, node in graph.nodes.items():
        if node.kind != 14:
            continue
        path, _ = producer(graph, face_identity(graph, face))
        paths[face] = path
    own = {face: path for face, path in paths.items() if path[1] == feature_id}
    require(len(own) == 4, "Unexpected number of cut faces")
    cap_z = [value(graph, reference(graph, face, "surface"), "pvec")[2]
             for face, path in paths.items() if path[0] == 40]
    for side, before, after in limits:
        require(len(cap_z) == 2 and min(cap_z) < after < max(cap_z) and before * after > 0,
                "The new limit would change the topology")
        floor, = (face for face, path in own.items() if path[0] == 81 and path[4:] == [side, 0, 0])
        _move_floor(graph, own, floor, before, after)
    return graph.encode(xt), tuple(sorted(cap_z))


def _move_floor(graph, own, floor, before, after):
    floor_surface = reference(graph, floor, "surface")
    require(value(graph, floor_surface, "pvec")[2] == before, "The cut depth disagrees with its end face")
    start = reference(graph, reference(graph, floor, "loop"), "fin")
    ring = []
    fin = start
    while fin not in ring and len(ring) <= 4:
        ring.append(fin)
        fin = reference(graph, fin, "forward")
    require(fin == start and len(ring) == 4, "Expected a four-sided floor")
    vertices = {reference(graph, fin, "vertex") for fin in ring}
    points = {reference(graph, v, "point") for v in vertices}
    require(len(points) == 4 and all(isclose(value(graph, i, "pvec")[2], before, rel_tol=0, abs_tol=2e-15) for i in points),
            "The cut floor vertices disagree with its end face")
    xy = [value(graph, i, "pvec")[:2] for i in points]
    # Solver-created corners on the same side can differ by a few attometres.
    # Each corner must still match exactly one of the four extrema combinations.
    xs, ys = zip(*xy)
    require(max(xs) - min(xs) > 4e-15 and max(ys) - min(ys) > 4e-15,
            "The cut floor has indistinguishable corners")
    for x in (min(xs), max(xs)):
        for y in (min(ys), max(ys)):
            require(sum(abs(px - x) <= 2e-15 and abs(py - y) <= 2e-15 for px, py in xy) == 1,
                    "The cut floor is not an axis-aligned rectangle")
    affected = set(points)
    for face in own:
        surface = reference(graph, face, "surface")
        if isclose(value(graph, surface, "pvec")[2], before, rel_tol=0, abs_tol=2e-15):
            affected.add(surface)
    for edge, node in graph.nodes.items():
        if node.kind != 16:
            continue
        curve = reference(graph, edge, "curve")
        require(graph.nodes[curve].kind == 30, "Unknown curve on this stock")
        if not isclose(value(graph, curve, "pvec")[2], before, rel_tol=0, abs_tol=2e-15):
            continue
        fin = reference(graph, edge, "fin")
        ends = {reference(graph, fin, "vertex"), reference(graph, reference(graph, fin, "other"), "vertex")}
        require(ends & vertices, "A moving line does not touch the edited floor")
        affected.add(curve)
    require({i for i,n in graph.nodes.items() if n.kind in (29,30,50) and isclose(value(graph,i,"pvec")[2], before, rel_tol=0, abs_tol=2e-15)} == affected,
            "Unrelated geometry occupies the edited floor")
    if before == after:
        return
    for i in affected:
        x, y, _ = value(graph, i, "pvec")
        graph.set_value(graph.nodes[i], "pvec", [x, y, after])


def _rewrite(part, pocket, new_mm, second_mm, *, original_xy=()):
    return _verified_depth(part, pocket, new_mm, second_mm, original_xy=original_xy)[0]


def _verified_depth(part, pocket, new_mm, second_mm, *, original_xy=()):
    name = pocket["name"]
    codec = codecs()[0]
    archive = codec["parse_archive"](part)
    version = format_from_streams({k: v.expanded for k, v in archive.streams.items()})
    require(version in _SCHEMAS and f"_MO_VERSION_{version}/History" in archive.streams
            and [k for k in archive.streams if k.endswith("-ResolvedFeatures")] == [HISTORY],
            "Unknown native corner-pocket file generation or configuration")
    require((version == 17000) == (PMI in archive.streams), "Unexpected pocket annotation layout")
    config = archive.streams[CONFIG].expanded
    unit, places = _length_format(config, read_classes(config))
    history = archive.streams[HISTORY].expanded
    index = archive.streams[KEYWORDS].expanded
    pmi = archive.streams[PMI].expanded if version == 17000 else None
    if pocket.get("both_directions"):
        require(second_mm is not None, "The second native depth is missing")
        owner, = (n for n in read_names(history) if n.value == name and n.object_id is not None)
        rows = corner_pocket_dual_depth.owned_depth_rows(history, feature_id=owner.object_id, name=name, version=version)
        edited, keywords, annotations = corner_pocket_dual_depth.rewrite_depths(
            history, index, pmi, feature_id=owner.object_id, name=name, rows=rows,
            new_mm={"D1": new_mm, "D2": second_mm}, display_places=places, display_unit=unit)
        limits = []
        for side, key in ((1, "D1"), (0, "D2")):
            at = rows[key][0] + 71
            before = unpack_from("<d", history, at)[0]
            after = unpack_from("<d", edited, at)[0]
            limits.append((side, before, after))
        changed = edited != history
    else:
        owner, edited, keywords, annotations, limits, changed = _single_depth(
            history, index, pmi, name, version, new_mm, unit, places)
    active, journal = split_partition(archive.streams[PARTITION].expanded)
    replacement, caps = _geometry(active, owner.object_id, limits, _SCHEMAS[version])
    replay_only = False
    try:
        require_stock_rollback(journal, stock_limits=caps, schema=_SCHEMAS[version], reversed_cut=bool(pocket.get("reverse")),
                               second_direction=bool(pocket.get("both_directions")), primary=active)
    except ValueError:
        if not original_xy or version != 17000 or not pocket.get("both_directions") or pocket.get("reverse"):
            raise
        from .native_corner_pocket_resize_geometry import rewrite_partition
        # Some verified source parts already contain edited sketch dimensions.
        # Replay their active and rollback states in the measured stock coordinates.
        try:
            rewrite_partition(archive.streams[PARTITION].expanded, before_mm=original_xy, after_mm=original_xy,
                              cut_depths_mm=(pocket["depth"], pocket["depth2"]), stock_limits=caps)
        except ValueError:
            from .native_corner_depth_replay import verify_depth_edit
            pad, = (n for n in read_names(history) if n.object_id == 34)
            require(owner.object_id == 44, "Unqualified terminal Pocket identity")
            pad_rows = corner_pocket_dual_depth.owned_depth_rows(
                history, feature_id=34, name=pad.value, version=version, following_profile_id=35)
            for key, expected_id, expected_cap in (("D1", 29, caps[1]), ("D2", 30, caps[0])):
                offset, dim_id, length = pad_rows[key]
                require(dim_id == expected_id and length == abs(expected_cap)
                        and unpack_from("<d", history, offset + 71)[0] == expected_cap,
                        "The native Pad depths disagree with the stock caps")
            verify_depth_edit(active, journal, replacement, journal, stock_limits=caps, limits=limits,
                              dimensions=original_xy, feature_names=(pad.value, name))
            replay_only = True
    if not changed:
        return part, replay_only
    updates = {HISTORY: edited, KEYWORDS: keywords, PARTITION: frame(replacement) + journal}
    if annotations is not None:
        updates[PMI] = annotations
    data = codec["rewrite_archive"](archive, updates, relocate=True)
    return native_archive_cache.omit_display(codec, codec["parse_archive"](data)), replay_only


def _single_depth(history, index, pmi, name, version, new_mm, unit, places):
    owner, at, fields = _depth_fields(history, name, version)
    old = fields[0][1]
    limit = fields[1][1]
    depth = new_mm / 1000
    require(isfinite(depth) and depth > 0, "Expected a positive finite depth")
    edited = bytearray(history)
    for offset, previous in fields:
        pack_into("<d", edited, at + offset, depth if previous > 0 else -depth)
    xml = fromstring(index[index.index(b"<?xml "):])
    entry, = [item for item in xml if item.tag == "Extrusion" and item.get("id") == str(owner.object_id) and item.get("Name") == name]
    dim, = [dim for dim in entry if dim.get("Name") == "D1"]
    quantum = Decimal(1).scaleb(-places)
    def format_length(length):
        rounded = Decimal(str(length / unit)).quantize(quantum, rounding=ROUND_HALF_UP)
        return format(rounded.normalize(), "f")
    require(abs(float(dim.text) - old / unit) <= float(quantum) / 2 + 1e-12,
            "D1 display index disagrees with history")
    pattern = rb'<Extrusion\b[^>]*\bid="' + str(owner.object_id).encode() + rb'"[^>]*>[^<]*(?:<Dimension[^>]*>[^<]*</Dimension>)*</Extrusion>'
    match, = re.finditer(pattern, index)
    elem, n = re.subn(rb'(<Dimension Name="D1">)([^<]*)(</Dimension>)',
                      lambda m: m[1] + format_length(depth).encode() + m[3], match.group())
    require(n == 1, "D1 index must be unique on the owning feature")
    if pmi is not None:
        pmi = bytearray(pmi)
        pos = caption_offset(pmi, ("D1@" + name).encode("utf-8"), b"<DIM>", dimension_type=1)
        require(unpack_from(">d", pmi, pos)[0] == old, "D1 annotation disagrees with the driving depth")
        pack_into(">d", pmi, pos, depth)
        pmi = bytes(pmi)
    return (owner, bytes(edited), index[:match.start()] + elem + index[match.end():], pmi,
            [(1, limit, depth if limit > 0 else -depth)], new_mm != 1000 * old)



def _state(doc, body, *, legacy_second=None, sketch_normalizers=None, stock_depths=False):
    cut = body.Tip
    allowed = {body.Name: {"Shape"}, cut.Name: {"Length", "Shape", "AddSubShape"}}
    normalizers = dict(sketch_normalizers or {})
    if legacy_second is not None:
        # Earlier 0.5.0 development documents fingerprinted the second depth.
        # Compare just that field at its original value without touching the model.
        def original_second(root):
            field = root.find(".//Property[@name='Length2'][@type='App::PropertyLength']/Float")
            require(field is not None, "Missing saved second-depth property")
            field.set("value", format(legacy_second, ".16f"))
        normalizers[cut.Name] = original_second
    elif cut.SideType == "Two sides":
        allowed[cut.Name].add("Length2")
    # FreeCAD rebuilds display faces and intermediate B-reps when restoring an FCStd.
    # Sketch geometry, constraints, support and all Pad dimensions remain fingerprinted.
    for obj in doc.Objects:
        if obj.TypeId in ("PartDesign::Plane", "Sketcher::SketchObject"):
            allowed[obj.Name] = {"Shape"}
    allowed[cut.BaseFeature.Name] = {"Shape", "AddSubShape"}
    if stock_depths:
        allowed[cut.BaseFeature.Name].update(("Length", "Length2"))
    return _model_state(doc, editable_properties=allowed, stable_body_link=True,
                        stable_planar_attacher=True, property_normalizers=normalizers)


def remember(doc, body, path, tree):
    pocket = _candidate(tree)
    if not pocket or not body.Tip or body.Tip.TypeId != "PartDesign::Pocket" or body.Tip.Label != pocket["name"]:
        return
    original = sketch_edit.source_dimensions(tree)
    try:
        raw = read_source(path)
        from .native_corner_pocket_author import prepare_geometry_edit
        geometry, _ = prepare_geometry_edit(raw, (body.Tip.Label, body.Tip.BaseFeature.Label))
        _, replay_only = _verified_depth(geometry, pocket, body.Tip.Length.Value, body.Tip.Length2.Value,
                                         original_xy=tuple(r["system_value"] * 1000 for r in original))
        if replay_only:
            sketch_edit.inspect(body, original)
    except (ValueError, KeyError, IndexError, AttributeError, OSError, TypeError, StructError, ParseError):
        return
    states = {MARKER: sha256(raw).hexdigest(), _STATE: _state(doc, body)}
    if original and not replay_only:
        try:
            _, normalizers = sketch_edit.inspect(body, original)
            states[_XY_STATE] = _state(doc, body, sketch_normalizers=normalizers)
            if pocket.get("both_directions") and not pocket.get("reverse"):
                pad = body.Tip.BaseFeature
                before = (pad.Length.Value, pad.Length2.Value)
                from .native_corner_stock_depth import resize
                resize(geometry, before_mm=before, after_mm=before,
                       cut_depths_mm=(body.Tip.Length.Value, body.Tip.Length2.Value),
                       sketch_sizes_mm=tuple(row["system_value"] * 1000 for row in original))
                states[_STOCK_STATE] = _state(doc, body, sketch_normalizers=normalizers, stock_depths=True)
        except (ValueError, IndexError, KeyError, AttributeError):
            pass
    doc.Meta = {**doc.Meta, **states}


def write(doc, body, path, target, same_solid):
    raw = read_source(path)
    require(sha256(raw).hexdigest() == doc.Meta[MARKER], "The original native part has changed")
    tree = read_tree(str(path))
    pocket = _candidate(tree)
    require(pocket and body.Tip.Label == pocket["name"], "The source pocket is unavailable")
    state = _state(doc, body)
    original = sketch_edit.source_dimensions(tree)
    source_sizes = tuple(r["system_value"] * 1000 for r in original)
    sizes = source_sizes
    pad = body.Tip.BaseFeature
    pad_record, = [f for f in tree["features"] if f.get("type") == "Extrusion"]
    original_pad = (pad_record["depth"], pad_record["depth2"])
    pad_depths = (pad.Length.Value, pad.Length2.Value)
    stock_changed = any(not isclose(v, old, rel_tol=0, abs_tol=1e-10)
                        for v, old in zip(pad_depths, original_pad))
    if stock_changed:
        require(original and _STOCK_STATE in doc.Meta, "This native stock has no qualified Pad-depth record layout")
        sizes, normalizers = sketch_edit.inspect(body, original)
        require(_state(doc, body, sketch_normalizers=normalizers, stock_depths=True) == doc.Meta[_STOCK_STATE],
                "Keep the original stock, cut, sketch constraints and other document properties")
    elif state != doc.Meta[_STATE]:
        if original and _XY_STATE in doc.Meta:
            sizes, normalizers = sketch_edit.inspect(body, original)
            if _STOCK_STATE in doc.Meta:
                valid = _state(doc, body, sketch_normalizers=normalizers, stock_depths=True) == doc.Meta[_STOCK_STATE]
            else:
                valid = _state(doc, body, sketch_normalizers=normalizers) == doc.Meta[_XY_STATE]
            require(valid,
                    "Keep the original corner sketch constraints, feature links and other document properties")
        else:
            require(pocket.get("both_directions")
                    and _state(doc, body, legacy_second=pocket["depth2"]) == doc.Meta[_STATE],
                    "This corner-pocket writer supports edits to the cut depths only")
    new_mm = body.Tip.Length.Value
    second_mm = body.Tip.Length2.Value if pocket.get("both_directions") else None
    from .native_corner_pocket_author import name_authored_bodies, prepare_geometry_edit
    geometry, body_names = prepare_geometry_edit(raw, (pocket["name"], pad_record["name"]))
    if stock_changed:
        from .native_corner_stock_depth import resize_with_cut
        output = resize_with_cut(geometry, pocket=pocket, before_stock_mm=original_pad, after_stock_mm=pad_depths,
                                 after_cut_mm=(new_mm, second_mm), sketch_sizes_mm=source_sizes)
    else:
        output = _rewrite(geometry, pocket, new_mm, second_mm, original_xy=source_sizes)
    resizing = sizes != source_sizes
    if resizing:
        from .native_corner_pocket_resize import resize_archive
        output = resize_archive(output, before_mm=source_sizes, after_mm=sizes, cut_depths_mm=(new_mm, second_mm),
                                stock_depths_mm=pad_depths)
    if body_names:
        output = name_authored_bodies(output, body_names)
    with target.open("xb") as stream:
        stream.write(output)
    result = read_tree(str(target))
    edited = _candidate(result)
    if resizing or stock_changed:
        reread = sketch_edit.source_dimensions(result)
        require(len(reread) == 4 and all(a["name"] == b["name"] and a["edge_points"] == b["edge_points"]
                                         and isclose(b["system_value"] * 1000, size, rel_tol=1e-12, abs_tol=1e-10)
                                         for a, b, size in zip(original, reread, sizes, strict=True))
                and [(f["name"], f.get("parents"), f.get("type")) for f in result["features"]]
                == [(f["name"], f.get("parents"), f.get("type")) for f in tree["features"]],
                "The native sketch dimensions, leaders, or feature order disagree with the edits")
    new_pad, = [f for f in result["features"] if f.get("type") == "Extrusion"]
    require(all(isclose(v, new_pad[k], rel_tol=0, abs_tol=1e-8) for v,k in zip(pad_depths, ("depth","depth2")))
            and edited and (resizing or stock_changed or tree["features"][:-1] == result["features"][:-1])
            and isclose(edited["depth"], new_mm, rel_tol=1e-12, abs_tol=1e-12)
            and (edited.get("depth2") is None if second_mm is None else isclose(edited.get("depth2", 0), second_mm, abs_tol=1e-12))
            and edited.get("reverse") == pocket.get("reverse") and same_solid(body, target),
            "The native corner-pocket depth or rebuilt solid disagrees with the edit")
    require(read_source(path) == raw, "The source changed during export")
    return {MARKER: sha256(output).hexdigest(), _STATE: state}
