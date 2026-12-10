# SPDX-License-Identifier: LGPL-2.1-or-later
"""Keep the native 2018 square Pad or its 2024 resave editable across side and thickness changes."""

from collections import Counter
from decimal import Decimal, ROUND_HALF_UP
from itertools import product
from math import hypot, isfinite
import re
from struct import pack_into, unpack_from

from . import native_body_position as native
from .native_corner_pocket_journal import Journal
from .native_counterbore_pmi import PMI, caption_offset
from .native_cylinder_2022_parasolid import split_partition
from .native_cylinder_2024_records import _EXTRUSIONS, _length_format
from .native_patterned_cut_radius_rollback import frame
from .native_patterned_pmi import read_hash_rows
from .sldtree.archive import read_classes, read_names, read_scalars
from .sw2fc import xt

require = native.require


def _box(side, depth):
    half = side / 2
    return (half, depth / 2, -half, side, depth, 0., 0., 0., -side, hypot(half, depth / 2, half))


def _square(sketch):
    lines = sketch["sketch"]["segments"]
    require(len(lines) == 4 and all(r["kind"] == "line" and not r["construction"] for r in lines),
            "Expected a four-line square")
    edges = {frozenset((tuple(e["start"]), tuple(e["end"]))) for e in lines}
    side = max(p[0] for pair in edges for p in pair)
    a, b, c, d = (0., 0., 0.), (side, 0., 0.), (side, side, 0.), (0., side, 0.)
    require(isfinite(side) and 0 < side <= 1000 and edges == {frozenset(pair) for pair in ((a,b), (b,c), (c,d), (d,a))},
            "Unexpected 2018 sketch corner or line connectivity")
    dims = sketch["dimensions"]
    require(len(dims) == 1 and dims[0]["name"] == "D1@Sketch1"
            and dims[0].get("driving") and native.near(dims[0].get("system_value", -1), side * .001),
            "The square needs its original single side dimension")
    return side * .001


def _partition(data, side, old, new, *, new_side=None, version=11000):
    new_side = side if new_side is None else new_side
    require(len(data) < 131072, "Unexpected size for a one-body square Pad")
    active, tail = split_partition(data)
    rollback, rest = split_partition(tail)
    graph = native.codecs()[1]["decode"](xt, active)
    schemas = {11000: "SCH_3000310_30000_13006", 17000: "SCH_3501256_35102_13006"}
    require(not rest and graph.schema_name == schemas.get(version) and graph.encode(xt) == active,
            "Unknown square Pad material schema")
    marks = list(Journal(rollback, graph.schema_name, graph, expected_marks=3).replay())
    counts = [Counter(v.type for v in mark.values()) for mark in marks]
    require([(c[14], c[16], c[29]) for c in counts] == [(6, 12, 8), (0, 0, 0), (0, 0, 0)]
            and (counts[0][12], counts[0][30], counts[0][50]) == (1, 12, 6)
            and not set(counts[0]) - {12,13,14,15,16,17,18,19,29,30,50,70,74,79,80,81,82,83,98,101},
            "Unexpected square Pad topology or stored rollback shapes")
    corners = set(product((0., side), (0., old), (-side, 0.)))
    seen = set()
    moved = Counter()
    for node in graph.nodes.values():
        if node.kind not in (29, 30, 50):
            continue
        point = tuple(graph.value(node, "pvec"))
        matches = [corner for corner in corners if all(native.near(p, v) for p, v in zip(point, corner))]
        require(len(matches) == 1, "Unexpected original plane or line origin")
        corner = matches[0]
        if node.kind == 29:
            seen.add(corner)
        else:
            direction = graph.value(node, "direction" if node.kind == 30 else "normal")
            require(all(native.near(a, b) for a, b in zip(sorted(map(abs, direction)), (0., 0., 1.))),
                    "Unmeasured rectangular Pad direction")
        if corner[1] == old:
            moved[node.kind] += 1
        graph.set_value(node, "pvec", [new_side if new_side != side and corner[0] == side else point[0],
                                       new if new != old and corner[1] == old else point[1],
                                       -new_side if new_side != side and corner[2] == -side else point[2]])
    require(seen == corners and moved == {29: 4, 30: 8, 50: 5}, "Unmatched original top cap")
    return frame(graph.encode(xt)) + tail


def _values(data, out, at, before, after):
    stored = unpack_from("<%dd" % len(before), data, at)
    require(all(native.near(x, y) for x, y in zip(stored, before)), "Unexpected square Pad projection or parameter")
    for i, (old, new) in enumerate(zip(before, after, strict=True)):
        if old != new:
            pack_into("<d", out, at + 8 * i, new)


def _history(data, side, old, new, new_side, version):
    names = read_names(data)
    owners = {r.value: r for r in names if r.object_id is not None}
    classes = {kind: at for at, kind in read_classes(data)}
    sketch, pad = owners["Sketch1"], owners["Boss-Extrude1"]
    dims = read_scalars(data, names, sw_version=version)
    side_dim, = [d for d in dims if d.object_id == 29]
    drivers = [d for d in dims if d.offset > pad.offset]
    require(sketch.object_id == 25 and pad.object_id == 35 and sketch.offset < side_dim.offset < classes["moExtrusion_c"] < pad.offset
            and native.near(side_dim.value, side) and len(drivers) == 1 and drivers[0].object_id == 30
            and classes["ParallelPlaneDistanceDim_c"] < drivers[0].offset < classes["moFromEndSpec_c"],
            "Unexpected sketch or extrusion dimension ownership")
    out = bytearray(data)
    if new_side != side:
        from .sldtree.legacy_markers import _record_fields, _record_lists

        owned = data[sketch.offset:pad.offset]
        record, = _record_lists(owned)
        # Original external/reference points follow the four perimeter points
        # and retain their own lengths. Only the four shared perimeter points move.
        for index, xy in enumerate(((0.,0.), (side,side), (0.,side), (side,0.))):
            fields = _record_fields(owned, record.points[index])
            require(fields is not None, "Missing original shared sketch point")
            _values(data, out, sketch.offset + fields + 2, xy,
                    [new_side if v else 0. for v in xy])
        _values(data, out, side_dim.offset, [side], [new_side])
        anchor = classes["moSkDimHandleValG2_c"]
        for relative in (257, 281, 419, 443):
            offset = anchor + relative + (16 if version == 17000 else 0)
            _values(data, out, offset, [side], [new_side])
        for relative, sign in ((31,1), (47,-1), (55,1), (71,-1), (156,-1), (172,1)):
            _values(data, out, drivers[0].offset + relative, [sign * side], [sign * new_side])
    for delta in _EXTRUSIONS["Top Plane", False].positive_depth:
        _values(data, out, drivers[0].offset + delta, [old], [new])
    for owner, normal, anchor_rel in (("Front Plane", 2, 477), ("Top Plane", 1, 520), ("Right Plane", 0, 524)):
        start = owners[owner].offset
        center = start + anchor_rel + (4 if version == 17000 else 0)
        require(data[center-9:center] == bytes.fromhex("fcfffffffcffffff00"), "Unknown datum projection layout")
        before = list(_box(side, old)[:3])
        after = list(_box(new_side, new)[:3])
        before[normal] = after[normal] = 0.
        _values(data, out, center, before, after)
        extent, revised = (side, new_side) if normal == 1 else (old, new)
        _values(data, out, center - 47, [.55 * side, -.55 * side, .55 * extent, -.55 * extent],
                [.55 * new_side, -.55 * new_side, .55 * revised, -.55 * revised])
        if normal != 1:
            _values(data, out, start + 295, [old * 1.05], [new * 1.05])
        if normal == 2:
            _values(data, out, start + 287, [-side*.05], [-new_side*.05])
        elif normal == 1:
            _values(data, out, start + 283, [-side*.05, 0., -side*1.05], [-new_side*.05, 0., -new_side*1.05])
        else:
            _values(data, out, start + 303, [side*.05], [new_side*.05])
    # The native selection-time box stays fixed on a true subsequent Pad edit.
    return bytes(out)


def _lightweight(data, side, old, new, new_side):
    planes = [at for at, kind in read_classes(data) if kind == "moLWPlaneNodeData_c"]
    require(len(planes) == 1, "Unexpected lightweight plane directory")
    base = planes[0]
    out = bytearray(native.write_bounds(data, [4], _box(side, old), _box(new_side, new)))

    def bounds(normal, length, depth):
        model = _box(length, depth)
        center = list(model[:3])
        high = [c + 1.1 * (h - c) for c, h in zip(center, model[3:6])]
        low = [c + 1.1 * (l - c) for c, l in zip(center, model[6:9])]
        center[normal] = high[normal] = low[normal] = 0.
        return (*center, *high, *low, hypot(*(h - c for h, c in zip(high, center))))

    for relative, normal in ((139, 2), (533, 1), (931, 0)):
        at = base + relative
        _values(data, out, at, bounds(normal, side, old), bounds(normal, new_side, new))
        extent, revised = (side, new_side) if normal == 1 else (old, new)
        _values(data, out, at + 204, [.55 * side, -.55 * side, .55 * extent, -.55 * extent],
                [.55 * new_side, -.55 * new_side, .55 * revised, -.55 * revised])
    return bytes(out)


def _annotations(data, side, old, new_side, new):
    rows = read_hash_rows(data)
    require(len(rows) == 2, "Expected the two live native square annotation records")
    revised = bytearray(data)
    for label, kind, owner, before, after in ((b"D1@Sketch1", 0, 13, side, new_side),
                                              (b"D1@Boss-Extrude1", 1, 0, old, new)):
        row, = [payload for _, payload in rows if label in payload]
        require(data.count(row) == 1, "Ambiguous native annotation payload")
        offset = caption_offset(row, label, b"<DIM>", dimension_type=kind, object_id=owner,
                                reference_owner=f"<objID={owner}>".encode())
        require(native.near(unpack_from(">d", row, offset)[0], before),
                "The native annotation value disagrees with its original feature")
        if before != after:
            pack_into(">d", revised, data.index(row) + offset, after)
    return bytes(revised)


def changes(streams, plane, old, new, sketch, *, new_side=None, version=11000):
    side = _square(sketch)
    new_side = side if new_side is None else new_side
    require(isfinite(new_side) and .0001 <= new_side <= 1.0, "Unsupported 2018 square side length")
    require(plane == "Top Plane" and streams["Header2"] == streams[native.HEADER]
            and sum(k.endswith("-ResolvedFeatures") for k in streams) == 1,
            "Expected one Top Plane square Pad")
    config = streams[native.CONFIG]
    config_classes = read_classes(config)
    positions = [i + 52 for i, name in config_classes if name == "moTransRefPlaneData_c"]
    require(len(positions) == 1, "Unknown configuration bounding box")
    header = streams[native.HEADER]
    before, after = _box(side, old), _box(new_side, new)
    header = native.write_bounds(header, [len(header) - (160 if version == 17000 else 92)], before, after)
    unit, places = _length_format(config, config_classes)
    keywords = streams[native.KEYWORDS]
    dims = list(re.finditer(rb'<Extrusion id="35" Name="Boss-Extrude1" Type="Boss-Extrude"><Dimension Name="D1">([0-9.]+)</Dimension></Extrusion>',keywords))
    quantum = Decimal(1).scaleb(-places)
    require(len(dims) == 1 and abs(float(dims[0][1]) - old/unit) <= float(quantum)/2 + 1e-12,
            "Unexpected square Pad extrusion keyword driver")
    start, end = dims[0].span(1)
    value = Decimal(str(new / unit)).quantize(quantum, rounding=ROUND_HALF_UP)
    keywords = keywords[:start] + format(value.normalize(), "f").encode("ascii") + keywords[end:]
    if new_side != side:
        matches = list(re.finditer(rb'<Sketch id="25" Name="Sketch1" Dissectable="true"><Dimension Name="D1">([0-9.]+)</Dimension></Sketch>', keywords))
        require(len(matches) == 1 and abs(float(matches[0][1]) - side/unit) <= float(quantum)/2 + 1e-12,
                "Unexpected native square sketch keyword value")
        a, b = matches[0].span(1)
        length = Decimal(str(new_side / unit)).quantize(quantum, rounding=ROUND_HALF_UP)
        keywords = keywords[:a] + format(length.normalize(), "f").encode("ascii") + keywords[b:]
    updated = {
        native.PARTITION: _partition(streams[native.PARTITION], side, old, new, new_side=new_side, version=version),
        native.HISTORY: _history(streams[native.HISTORY], side, old, new, new_side, version),
        native.LIGHTWEIGHT: _lightweight(streams[native.LIGHTWEIGHT], side, old, new, new_side),
        native.CONFIG: native.write_bounds(config, positions, before, after),
        native.HEADER: header,
        "Header2": header,
        native.KEYWORDS: keywords,
    }
    if version == 17000:
        updated[PMI] = _annotations(streams[PMI], side, old, new_side, new)
    return updated
