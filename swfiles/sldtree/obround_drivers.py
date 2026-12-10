# SPDX-License-Identifier: LGPL-2.1-or-later
"""Bind circle dimensions and endpoint distances in measured 2024 obround and D sketches."""
from math import dist, isclose
from struct import pack, unpack_from

from .named_rectangles import handles
from .raw_array_sketches import _point, _record_heads, _segment, _tables


def _class(name):
    return b"\xff\xff\x01\x00" + pack("<H", len(name)) + name


def annotate(tree, data, names, scalars, segment_key):
    features = [f for f in tree["features"] if f.get("kind") != "plane"]
    if (len(features) < 2 or features[1].get("kind") != "extrude" or "sketch" not in features[0]
            or any(error.get("where") == features[0]["name"] for error in tree["errors"])):
        return
    feature = features[0]
    sketch = feature["sketch"]
    segments = sketch["segments"]
    dimensions = sketch["dimensions"]
    kinds = sorted(s["kind"] for s in segments)
    d_profile = kinds == ["arc","line"] and len(dimensions) == 2
    obround = kinds == ["arc","arc","arc","line","line"] and len(dimensions) == 3
    if ((not d_profile and not obround) or sketch.get("slots") or sketch.get("relations")
            or any(s.get("construction") for s in segments)):
        return
    owner = [n.offset for n in names if n.value == feature["name"] and n.object_id is not None]
    if len(owner) != 1:
        return
    begin = owner[0]
    end = min((n.offset for n in names if n.object_id is not None and n.offset > begin), default=len(data))
    owned = data[begin:end]
    tables = _tables(owned, _record_heads(owned))
    groups = [i for i, (_, _, is_points) in enumerate(tables) if is_points]
    if len(groups) != 1:
        return
    group = tables[groups[0]:]
    if len(group) != 3 or tuple(len(t[1]) for t in group) != ((3,1,1) if d_profile else (8,2,3)):
        return
    points = [_point(owned, o) for o in group[0][1]]
    if None in points:
        return
    actual = {segment_key(s): s["index"] for s in segments}
    line_pairs, arcs, incident = {}, [], {}
    for kind, (_, records, _) in zip(("line", "arc"), group[1:]):
        for slot, o in enumerate(records):
            shape = _segment(owned, o, points)
            if (shape is None or shape["kind"] != kind or shape.get("direction", 1) != 1
                    or unpack_from("<i", owned, o-4)[0] != slot+1):
                return
            key = segment_key(shape)
            if key not in actual:
                return
            idx = actual.pop(key)
            first, last = unpack_from("<HH", owned, o+64)
            if kind == "arc":
                arcs.append((idx, shape))
            else:
                line_pairs[frozenset((first, last))] = idx
            if first != last:
                incident.setdefault(first, []).append((idx, 1))
                incident.setdefault(last, []).append((idx, 2))
    if actual or len(incident) != (2 if d_profile else 4) or any(len(ends) != 2 for ends in incident.values()):
        return
    # Two radial records follow the final full circle. These controls carry no intervening
    # geometric relation group. The length driver follows both radial records.
    last_arc = group[2][1][-1]
    signature = pack("<iii", -2, -2, -2) + bytes(32) + pack("<H", 1 if d_profile else 2) + _class(b"sgCircleDim")
    if not owned.startswith(signature, last_arc+90):
        return
    lookup = {n.offset: n.value for n in names}
    owned_drivers = [s for s in scalars if begin < s.name_offset < end and not s.retired]
    if len(owned_drivers) != len(dimensions) or len({s.object_id for s in owned_drivers}) != len(dimensions):
        return
    # Later features can extend the MFC object map before the stock sketch.
    # Each measured map binds the entire three-driver group, including
    # the same radius declaration, selected operands and driving values.
    arc_ref = owned_drivers[0].offset+43
    if arc_ref+2 > end:
        return
    arc_class = unpack_from("<H", data, arc_ref)[0]
    aliases = {0x80bc: (0x80af, 0x80c5, 0x80c7, 0x80cb),
               0x80c3: (0x80b6, 0x80cc, 0x80ce, 0x80d2),
               0x80c7: (0x80ba, 0x80d0, 0x80d2, 0x80d6),
               0x80cb: (0x80be, 0x80d4, 0x80d6, 0x80da)}.get(arc_class)
    if aliases is None:
        return
    point_class, dim_class, length_class, entity_class = aliases
    if d_profile:
        # This smaller sketch registers one line and one arc before its first length parameter.
        if arc_class != 0x80bc:
            return
        length_class = 0x80c2
    found = []
    prefixes = (_class(b"sgCircleDim") + bytes(4) + _class(b"moLengthParameter_c"),
                pack("<HIH", dim_class, 0, length_class), _class(b"sgPntPntDist") + bytes(4) + pack("<H", length_class))
    roles = list(zip(("Radius","Diameter","Distance"),prefixes,(3,15,1)))
    if d_profile:
        roles = [roles[0],roles[2]]
    for driver, (kind,prefix,code) in zip(owned_drivers,roles,strict=True):
        n = driver.name_offset
        if data[n-len(prefix):n] != prefix:
            return
        header = driver.offset + 29
        if header+56 > end or not data.startswith(pack("<BBIii", 0, 0, code, 2, 0), header):
            return
        native_name = lookup[n]
        matched = [d for d in dimensions if d["name"] == native_name + "@" + feature["name"]
                   and d.get("system_value") == driver.value]
        if len(matched) != 1:
            return
        if kind == "Distance":
            refs = handles(data, header+14, point_class)
            if refs is None or frozenset(refs) not in line_pairs or not data.startswith(pack("<3H", 1, 1, 1), header+38):
                return
            idx = line_pairs[frozenset(refs)]
            amount = dist(points[refs[0]], points[refs[1]])
        else:
            cls, slot, empty, sub = unpack_from("<HHii", data, header+14)
            marker = _class(b"sgEntHandle") if kind == "Radius" else pack("<H", entity_class)
            if (cls != arc_class or slot >= len(arcs) or (empty, sub) != (-1, 0)
                    or not data.startswith(marker + bytes.fromhex("7f77feffffffffffffff"), header+26)):
                return
            idx, arc = arcs[slot]
            if arc["full_circle"] != (kind == "Diameter"):
                return
            amount = arc["radius"] * (2 if kind == "Diameter" else 1)
        if not isclose(amount, driver.value*1000, abs_tol=1e-7, rel_tol=0):
            return
        found.append((matched[0], native_name, kind, idx, amount))
    if len({r[3] for r in found}) != len(dimensions):
        return
    sketch["native_shared_endpoints"] = list(incident.values())
    field = "native_d_profile_drivers" if d_profile else "native_obround_drivers"
    # A measured arc can differ from its authoritative driving value by one ULP.
    sketch[field] = [(n, k, i, dim["system_value"] * 1000 if d_profile else a)
                     for dim, n, k, i, a in found]
    for row, _, _, _, _ in found:
        row["driving"] = True

