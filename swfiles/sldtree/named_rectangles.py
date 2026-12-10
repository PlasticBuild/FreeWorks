# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read the two-point dimension and anchor records of measured 2024 rectangular sketch pairs."""
from math import dist, isclose
from collections import Counter
import re
from struct import pack, unpack_from

from .archive import read_classes


def handles(data, position, kind):
    if position < 0 or position + 24 > len(data):
        return None
    a, first, s, t, b, second, u, v = unpack_from("<HHiiHHii", data, position)
    if a == b == kind and (s, t, u, v) == (-1, 0, -1, 0):
        return first, second
    return None


def relation(data, number, kind):
    header = pack("<i16xIIHI", -1, number, 2, 0, 0xfffe)
    return [handles(data, row.end(), kind) for row in re.finditer(re.escape(header), data)]


def dimension_record(history, scalar, *, class_shift=0):
    name = scalar.name_offset
    length = b"moLengthParameter_c"
    definition = b"\xff\xff\x01\x00" + pack("<H", len(length)) + length
    if history[max(0, name-len(definition)):name] == definition:
        end = name - len(definition)
    elif history[name-2:name] == pack("<H", 0x80d6 + class_shift):
        end = name - 2
    else:
        return None
    if history[end-4:end] != bytes(4):
        return None
    cls = end - 4
    for axis, typ, alias in (("x", b"sgPntPntHorDist", b"\xd4\x80"),
                             ("y", b"sgPntPntVertDist", b"\xdb\x80")):
        declaration = b"\xff\xff\x01\x00" + pack("<H", len(typ)) + typ
        if (history[max(0, cls-len(declaration)):cls] == declaration
                or history[cls-2:cls] == pack("<H", int.from_bytes(alias, "little") + class_shift)
                and history.find(declaration, 0, cls) >= 0):
            break
    else:
        return None
    start = scalar.offset + 29
    status = history[start:start+14]
    if status == pack("<BBIii", 0, 0, 1, 2, 0):
        driving = True
    elif status == pack("<BBIii", 1, 0, 1, 3, 0):
        driving = False
    else:
        return None
    refs = handles(history, start+14, 0x80b6 + class_shift)
    if not refs or history[start+38:start+44] != pack("<3H", 1, 1, 1):
        return None
    return axis, driving, refs


def owning_edge(segments, points, pair):
    selected = [points[i]["at"] for i in pair if 0 <= i < 4 and i < len(points)]
    if len(selected) != 2:
        return None
    matches = []
    for edge in segments:
        if edge["kind"] != "line" or edge.get("construction"):
            return None
        for start, end, positions in ((edge["start"], edge["end"], (1, 2)), (edge["end"], edge["start"], (2, 1))):
            if dist(start, selected[0]) < 1e-8 and dist(end, selected[1]) < 1e-8:
                matches.append((edge["index"], *positions))
    return matches[0] if len(matches) == 1 else None


def external_stock_vertex(owned, stock, names, partition):
    from ..native_body_position import codecs
    from ..native_cylinder_2022_parasolid import split_partition
    from ..native_full_revolve_topology import attributes, reference, value, walk
    from ..sw2fc import xt

    offsets = [i for i, name in read_classes(owned) if name == "moVertexRef_c"]
    owners = [n.object_id for n in names if n.value == stock and n.object_id is not None]
    if len(offsets) != 1 or len(owners) != 1:
        return None
    at = offsets[0]
    if (len(owned) < at + 165 or owned[at+19:at+31] != b"\xff" * 8 + pack("<I", 3)
            or owned[at+97:at+101] != bytes(4)
            or owned[at+129:at+141] != bytes.fromhex("684200000000000001000000")):
        return None
    records = [unpack_from("<5I", owned, at+offset) for offset in (57,77,101)]
    if (any(row[2] != owners[0] for row in records)
            or records[0][:2] != records[2][:2] or records[1][1] != records[0][1]
            or records[1][0] == records[0][0]):
        return None
    point = unpack_from("<3d", owned, at+141)
    try:
        main, _ = split_partition(partition)
        graph = codecs()[1]["decode"](xt, main)
        vertex, = [i for i, n in graph.nodes.items() if n.kind == 18 and
                   dist(point, value(graph, reference(graph, i, "point"), "pvec")) < 1.e-12]
        faces = []
        for i, n in graph.nodes.items():
            if n.kind != 14:
                continue
            if any(reference(graph, fin, "vertex") == vertex
                   for loop in walk(graph, reference(graph, i, "loop"), "next")
                   for fin in walk(graph, reference(graph, loop, "fin"), "forward")):
                owner = attributes(graph, i)["FACE_ID_2001"][0]
                faces.append((owner[1], owner[2], owner[4]))
        if Counter(faces) == Counter(row[2:] for row in records):
            return {"source": stock, "point_mm": [1000 * n for n in point]}
    except (KeyError, ValueError, IndexError, TypeError):
        pass
    return None


def annotate(tree, data, names, scalars, partition, *, class_shift=None):
    features = [x for x in tree["features"] if x.get("kind") != "plane"]
    if [x["type"] for x in features] not in (["ProfileFeature", "Extrusion"],
                                             ["ProfileFeature", "Extrusion", "ProfileFeature", "Cut"]):
        return
    labels = {n.offset: n.value for n in names}
    # The native MFC class table for the measured two-feature stock is
    # seven entries shorter before the cut and its supporting sketch exist.
    if class_shift is None:
        class_shift = -7 if len(features) == 2 else 0
    for feature, following in zip(features[::2], features[1::2]):
        sketch = feature.get("sketch", {})
        segments = sketch.get("segments", ())
        points = sketch.get("points", ())
        dimensions = sketch.get("dimensions", ())
        if len(dimensions) != 2 or len(segments) != 4 or len(points) < 4:
            continue
        bounds = [[n.offset for n in names if n.value == x["name"] and n.object_id is not None]
                  for x in (feature, following)]
        if any(len(b) != 1 for b in bounds):
            continue
        a, b = bounds[0][0], bounds[1][0]
        edits = []
        for dim in dimensions:
            candidates = [s for s in scalars if a < s.name_offset < b
                          and dim["name"] == labels[s.name_offset] + "@" + feature["name"]]
            if len(candidates) != 1:
                break
            record = dimension_record(data, candidates[0], class_shift=class_shift)
            if record is None:
                break
            axis, driving, pair = record
            edge = owning_edge(segments, points, pair)
            if edge is None:
                break
            axis_index = 0 if axis == "x" else 1
            value = points[pair[1]]["at"][axis_index] - points[pair[0]]["at"][axis_index]
            if not isclose(abs(value), candidates[0].value*1000, abs_tol=1.e-7):
                break
            edits.append((dim, dict(axis=axis, driving=driving, point_ids=list(pair), edge_points=list(edge))))
        if len(edits) != 2 or {props["axis"] for _, props in edits} != {"x", "y"}:
            continue
        owned = data[a:b]
        anchors = relation(owned, 9, 0x80b6 + class_shift)
        if anchors not in ([(4, 0)], [(5, 0)]):
            continue
        ext = anchors[0][0]
        origin = b"\xff\xfe\xff\x0d" + "Point1@Origin".encode("utf-16-le")
        vertex = b"\xff\xfe\xff\x06" + "Vertex".encode("utf-16-le")
        anchor = None
        source = {}
        if owned.count(origin) == 1 and vertex not in owned:
            anchor = "origin"
        elif owned.count(vertex) == 1 and origin not in owned and ext == 4 and feature is not features[0]:
            source = external_stock_vertex(owned, features[1]["name"], names, partition)
            if source is not None:
                anchor = "external_vertex"
        if anchor is None:
            continue
        for dim, props in edits:
            dim.update(props)
        sketch["rectangle_anchor"] = {"kind": anchor, "point": 0, "external_handle": ext, **source}
        sketch["corner_on_origin"] = anchor == "origin"
        # Native segment 2 (left) is equal in length to segment 1 (bottom) on the square controls.
        if relation(owned, 14, 0x80c1 + class_shift) == [(2, 1)]:
            left = owning_edge(segments, points, (0, 2))
            bottom = owning_edge(segments, points, (0, 3))
            if left and bottom:
                sketch["rectangle_equal_edges"] = [left[0], bottom[0]]
