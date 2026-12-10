# SPDX-License-Identifier: LGPL-2.1-or-later
"""Recover a single point-distance driver and equal edges from a legacy constrained square."""

from collections import Counter
from math import dist, isclose
import re
from struct import pack, unpack_from

from .legacy_markers import _curve_fields, _emit_curve, _external_record, _point_coordinates, _record_lists
from .named_rectangles import handles, relation


def _declaration(label):
    return pack("<HHH", 65535, 1, len(label)) + label


def _live_dimension(owned, base, names, scalars, sketch_name, public, point_class, distance_aliases):
    slots = [s for s in scalars if base <= s.name_offset < base + len(owned)]
    live = []
    previous_alias = None
    for idx, slot in enumerate(slots):
        name, at = slot.name_offset - base, slot.offset - base

        if idx == 0:
            prefixes = (_declaration(b"sgPntPntDist") + bytes(4) + _declaration(b"moLengthParameter_c"),)
        else:
            prefixes = tuple(pack("<H4xH", code, code + 2) for code in distance_aliases)
        matched = next((p for p in prefixes if owned[:name].endswith(p)), None)
        if matched is None or (idx > 1 and matched != previous_alias):
            return None
        previous_alias = matched
        status = owned[at + 29 : at + 43]
        if status == pack("<BBIHIH", 0, 0, 1, 2, 0, 0):
            pair = handles(owned, at + 43, point_class)
            if not pair or owned[at + 67 : at + 73] != pack("<3H", 1, 1, 1):
                return None
            live.append((names[slot.name_offset] + "@" + sketch_name, slot.value, pair))
        elif status not in (pack("<BBIHIH", 0, 0, 1, 2, 1, 0), pack("<BBIHIH", 1, 0, 1, 2, 1, 0)):
            return None
    if len(live) == 1 and live[0][0] == public:
        return live[0][1:]


def annotate(tree, data, names, scalars, version):
    features = [f for f in tree["features"] if f.get("kind") != "plane"]
    if [f.get("type") for f in features] != ["ProfileFeature", "Extrusion"]:
        return
    feature, pad = features
    sketch = feature.get("sketch", {})
    dims, segments = sketch.get("dimensions", []), sketch.get("segments", [])
    if len(dims) != 1 or len(segments) != 4 or pad.get("parents") != [feature["name"]]:
        return
    owners = [n for n in names if n.object_id is not None and n.value in (feature["name"], pad["name"])]
    if [n.value for n in owners] != [feature["name"], pad["name"]]:
        return
    base, end = [n.offset for n in owners]
    owned = data[base:end]
    lists = _record_lists(owned)
    if len(lists) != 1 or len(lists[0].curves) != 5:
        return
    record = lists[0]
    points = [_point_coordinates(owned, off) for off in record.points]
    if version == 11000:
        point_class, line_class, distance_aliases = 0x80AA, 0x80B5, (0x80C6,)
    elif version == 17000:
        point_class, line_class, distance_aliases = 0x80AD, 0x80B8, (0x80C9, 0x80CB)
    else:
        return
    # Each of the six non-dimensional relations has the same native operand prefix.
    rows = re.escape(pack("<i16x", -1)) + b"(.{4})" + re.escape(pack("<IHI", 2, 0, 0xFFFE))
    if sorted(unpack_from("<I", m[1])[0] for m in re.finditer(rows, owned, re.DOTALL)) != [4, 4, 5, 5, 9, 14]:
        return
    axis = {}
    for number, label in ((4, "x"), (5, "y")):
        header = pack("<i16xIIHI", -1, number, 2, 0, 0xFFFE)
        for match in re.finditer(re.escape(header), owned):
            at = match.end()
            if at + 12 > len(owned):
                return
            kind, ident, terminator, reserved = unpack_from("<HHii", owned, at)
            if kind != line_class or ident in axis or (terminator, reserved) != (-1, 0):
                return
            axis[ident] = label
    if len(axis) != 4:
        return
    endpoints = {}
    edges = {}
    for handle, offset in enumerate(record.curves):
        line, warning = _emit_curve(owned, offset, points)
        if warning:
            return
        if line is None:
            continue
        i = len(edges)
        field = _curve_fields(owned, offset)
        if (
            i >= 4
            or field is None
            or line["kind"] != "line"
            or line["construction"]
            or {**line, "index": i} != segments[i]
        ):
            return
        p, q = unpack_from("<2H", owned, field)
        change = [abs(a - b) > 1e-7 for a, b in zip(points[p], points[q])]
        if change != [axis.get(handle) == "x", axis.get(handle) == "y", False]:
            return
        edges[handle] = i
        endpoints[handle] = (p, q)
    degrees = Counter(point for pair in endpoints.values() for point in pair)
    if edges.keys() != axis.keys() or len(degrees) != 4 or any(n != 2 for n in degrees.values()):
        return
    if any(
        {axis[key] for key, pair in endpoints.items() if point in pair} != {"x", "y"} for point in degrees
    ):
        return
    origin = relation(owned, 9, point_class)
    equals = relation(owned, 14, line_class)
    if len(origin) != 1 or not origin[0] or len(equals) != 1 or not equals[0]:
        return
    external, local = origin[0]
    if not (
        0 <= local < len(points)
        and 0 <= external < len(points)
        and local in degrees
        and points[local] == (0.0, 0.0, 0.0)
        and _external_record(owned, record.points[external])
        and owned[record.points[external] : (record.points + record.curves)[external + 1]].count(
            "Point1@Origin".encode("utf-16le")
        )
        == 1
    ):
        return
    left, right = equals[0]
    if left not in edges or right not in edges or axis[left] == axis[right]:
        return
    driver = _live_dimension(
        owned,
        base,
        {n.offset: n.value for n in names},
        scalars,
        feature["name"],
        dims[0]["name"],
        point_class,
        distance_aliases,
    )
    if driver is None:
        return
    amount, pair = driver
    matching = [handle for handle, pp in endpoints.items() if set(pp) == set(pair)]
    if (
        len(matching) != 1
        or amount <= 0
        or not all(
            isclose(dist(points[a], points[b]), amount * 1000, rel_tol=0, abs_tol=1e-7)
            for a, b in endpoints.values()
        )
    ):
        return
    (handle,) = matching
    first, last = (1, 2) if pair == endpoints[handle] else (2, 1)
    dims[0].update(
        system_value=amount,
        axis=axis[handle],
        driving=True,
        measure="Distance",
        point_ids=list(pair),
        edge_points=[edges[handle], first, last],
    )
    sketch["rectangle_equal_edges"] = [edges[left], edges[right]]
    anchor_edge, anchor_pos = next(
        (edges[key], pair.index(local) + 1) for key, pair in endpoints.items() if local in pair
    )
    sketch["rectangle_anchor"] = {
        "kind": "origin",
        "point": local,
        "external_handle": external,
        "endpoint": [anchor_edge, anchor_pos],
    }
    sketch["corner_on_origin"] = True
