# SPDX-License-Identifier: LGPL-2.1-or-later
"""Bind the measured one-face inward Shell to a circular Pad's original cap."""

from collections import Counter
from math import isclose, isfinite
from struct import unpack_from
from zlib import decompressobj

from ..sw2fc import partition, xt
from .archive import read_classes


ANNOTATION = "native_cylinder_shell"
HISTORY = "Contents/Config-0-ResolvedFeatures"
PARTITION = "Contents/Config-0-Partition"
FEATURES = ("Sketch1", "Boss-Extrude1", "Shell1")
NAMESPACE = bytes.fromhex("7dc39425ad49b254") * 2
THICKNESS_FIELDS = (1250, 1639, 1663, 1809, 1833)
PRIMARY_NODES_BY_SIZE = {5878: 151, 6266: 159, 6654: 167, 7042: 175}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def near(left, right):
    return isclose(left, right, rel_tol=0, abs_tol=2e-13)


def node(graph, index, name):
    result = graph.nodes.get(index)
    require(result is not None and result.name == name, f"The Shell {name} reference does not resolve")
    return result


def _identity_map(graph):
    result = {}
    measured = {"ATOM_ID_2001", "LAST_BODY_MODIFYING_FEATURE_ID", "FACE_ID_2001"}
    for attribute in graph.nodes.values():
        if attribute.name != "ATTRIBUTE":
            continue
        definition = node(graph, attribute["definition"], "ATTRIB_DEF")
        identity = node(graph, definition["identifier"], "ATT_DEF_ID")["string"]
        if identity not in measured:
            continue
        fields = tuple(tuple(node(graph, ref, "INT_VALUES")["values"]) for ref in attribute["fields"] if ref)
        key = (attribute["owner"], identity)
        require(fields and key not in result, "Duplicate or missing Shell entity identity")
        result[key] = fields[0]
    return result


def _rings(graph, face):
    loops, edges, circles = set(), [], []
    pointer = face["loop"]
    while pointer:
        require(pointer not in loops and len(loops) < 2, "Unmeasured Shell face loop count")
        loops.add(pointer)
        loop = node(graph, pointer, "LOOP")
        fin = node(graph, loop["fin"], "FIN")
        require(fin["loop"] == pointer and fin["forward"] == fin["backward"] == fin.index,
                "Expected one circular edge in each Shell loop")
        edge = node(graph, fin["edge"], "EDGE")
        curve = graph.nodes.get(edge["curve"])
        require(curve is not None and curve.name in ("CIRCLE", "TRIMMED_CURVE"), "Unmeasured Shell edge curve")
        if curve.name == "TRIMMED_CURVE":
            curve = node(graph, curve["basis_curve"], "CIRCLE")
        centre = curve["centre"]
        require(len(centre) == 3 and near(centre[0], 0) and near(centre[1], 0), "Expected coaxial Shell rims")
        edges.append(edge.index)
        circles.append((centre[2], curve["radius"]))
        pointer = loop["next"]
    return tuple(sorted(circles)), tuple(edges)


def _primary(payload):
    require(len(payload) >= 36, "Expected a framed native Shell partition")
    size, guid, expanded, packed = unpack_from("<I16sII", payload)
    end = 4 + size
    require(guid == partition.GUID and size == packed + 32 and end <= len(payload)
            and expanded in PRIMARY_NODES_BY_SIZE and payload[end - 8:end] == bytes(8), "Unmeasured Shell primary framing")
    decoder = decompressobj()
    raw = decoder.decompress(payload[28:28 + packed], expanded + 1)
    require(len(raw) == expanded and decoder.eof and not decoder.unused_data and not decoder.unconsumed_tail
            and partition.kind_of(raw) == "partition", "Malformed Shell primary transmit")
    graph = xt.parse(raw, binary=True)
    require(graph.header["schema"] == "SCH_3501256_35102_13006"
            and len(graph.nodes) == PRIMARY_NODES_BY_SIZE[expanded], "Unmeasured Shell primary schema or node inventory")
    return graph


def _bound_cap(payload, pad_id, pad_stamp, shell_id, thickness):
    graph = _primary(payload)
    counts = graph.counts()
    expected = {"BODY": 1, "FACE": 5, "EDGE": 4, "PLANE": 3, "CYLINDER": 2, "CIRCLE": 4,
                "REGION": 2, "SHELL": 2, "FIN": 8, "LOOP": 8}
    require(all(counts.get(kind) == count for kind, count in expected.items()), "Unmeasured inward Shell topology")
    attrs = _identity_map(graph)
    body, = (n for n in graph.nodes.values() if n.name == "BODY")
    require(attrs.get((body.index, "ATOM_ID_2001")) == (101,)
            and attrs.get((body.index, "LAST_BODY_MODIFYING_FEATURE_ID")) == (shell_id,), "Shell body ownership changed")
    radius, height = .01, .015
    inner = radius - thickness
    top = (40, pad_id, pad_stamp, 0, 1, 0)
    bottom = (40, pad_id, pad_stamp, 0, 0, 0)
    wall = (74, pad_id, pad_stamp, 0, 1)
    measure = {top: ("PLANE", height, ((height, inner), (height, radius))),
               bottom: ("PLANE", 0, ((0, radius),)), wall: ("CYLINDER", radius, ((0, radius), (height, radius))),
               (65, *bottom): ("PLANE", thickness, ((thickness, inner),)),
               (65, *wall): ("CYLINDER", inner, ((thickness, inner), (height, inner)))}
    centre = None
    edges = Counter()
    cavity_stamps = set()
    for face in (n for n in graph.nodes.values() if n.name == "FACE"):
        key = attrs.get((face.index, "FACE_ID_2001"), ())
        if key[:1] == (65,):
            require(len(key) > 4 and key[1] == shell_id and key[2] > 0 and key[3] == 0,
                    "A cavity face does not descend from this native Shell")
            cavity_stamps.add(key[2])
            key = (65, *key[4:])
        require(key in measure, "A Shell face lost its Pad or Shell identity")
        kind, value, expected = measure.pop(key)
        surf = node(graph, face["surface"], kind)
        pos = surf["pvec"]
        require(near(pos[0], 0) and near(pos[1], 0), "A Shell surface is off-axis")
        axis = surf["axis" if kind == "CYLINDER" else "normal"]
        require(near(axis[0], 0) and near(axis[1], 0) and near(abs(axis[2]), 1), "A Shell surface is tilted")
        require(near(surf["radius"] if kind == "CYLINDER" else pos[2], value), "A Shell surface dimension changed")
        rings, boundaries = _rings(graph, face)
        require(len(rings) == len(expected) and all(near(z, ez) and near(r, er)
                for (z, r), (ez, er) in zip(rings, expected)), "Shell rim, floor, or cylinder boundaries disagree")
        edges.update(boundaries)
        if key == top:
            centre = [coord * 1000 for coord in pos]
    require(not measure and centre is not None and len(cavity_stamps) == 1
            and len(edges) == 4 and set(edges.values()) == {2},
            "The Shell faces do not share one coherent four-edge topology")
    return centre


def _class(classes, name):
    offsets = [offset for offset, label in classes if label == name]
    require(len(offsets) == 1, f"Expected one native {name} declaration")
    return offsets[0]


def _record(names, label, identity):
    matches = [value for value in names if value.value == label and value.object_id == identity]
    require(len(matches) == 1, f"Missing native {label} ID {identity}")
    return matches[0]


def _selector(payload, shell, composite, chooser, pad_id):
    require(composite == shell + 310
            and unpack_from("<4HBII", payload, composite + 18) == (0x802b, 2, 0, 0x0040, 0, 101, 101),
            "The Shell composite does not select the measured input body")
    face_at = composite + 104
    alias, count, zero, hops, flags, serial = unpack_from("<H5I", payload, face_at)
    require((alias, count, zero, hops, flags) == (0x80e8, 1, 0, 3, 512) and serial > 0
            and payload[face_at + 22:face_at + 38] == NAMESPACE, "Expected one removed Shell face in the measured namespace")
    start, wall_at = face_at + 40, face_at + 64
    cap = unpack_from("<4H4I", payload, start)
    wall = unpack_from("<4H3I", payload, wall_at)
    require(cap[:4] == (0x80ea, 0, 0x80ec, 0xef) and wall[:4] == (0x80f3, 0, 0x80ec, 0xef)
            and cap[4] == wall[4] == pad_id and cap[5] == wall[5] > 0 and cap[6:] == (1, 0) and wall[6] == 1,
            "There is no supported Pad-cap and wall producer path for the removed face")
    match = payload[start:wall_at + 20]
    require(payload[chooser:shell].count(match) == 1, "The Shell face path does not resolve uniquely in its Pad chooser")
    return cap[5]


def annotate(tree, raw, streams, resolved, names, scalars, version):
    """Attach the measured selector after all source and geometry checks pass."""
    modeling = [feature for feature in tree["features"] if feature.get("kind") != "plane"]
    require([(item["name"], item["type"]) for item in modeling] == list(zip(FEATURES, ("ProfileFeature", "Extrusion", "Shell")))
            and not any(item.get("suppressed") for item in modeling), "Unmeasured editable Shell feature history")
    sketch, pad, feature = modeling
    require(sketch.get("parents") == ["Front Plane"] and pad.get("parents") == [FEATURES[0]]
            and feature.get("parents") == [FEATURES[1]] and pad.get("operation") == "join"
            and pad.get("end") == "blind" and pad.get("depth") == 15
            and not any(pad.get(prop) for prop in ("reverse", "both_directions", "draft")),
            "The Shell does not follow its measured blind Pad")
    profile = sketch.get("sketch", {})
    curves = profile.get("segments", [])
    require(len(curves) == 1 and curves[0].get("full_circle") and not curves[0].get("construction")
            and curves[0].get("center") == [0, 0, 0] and near(curves[0].get("radius", 0), 10),
            "Expected one centered R10 Pad profile")
    require(version == 17000 and resolved is not None and resolved[0] == HISTORY
            and streams.get("Contents/CnfgObjs") == b"\0" * 4 + b"\xff\xfe\xff\0" * 2
            and sum(name.endswith("ResolvedFeatures") for name in streams) == 1,
            "This Shell does not have the measured single native configuration")
    ids = [row["source_id"] for label in FEATURES for row in raw if row["name"] == label]
    require(ids == [26, 33, 35], "The Sketch, Pad and Shell identities do not agree with the native index")
    payload = resolved[1]
    classes = read_classes(payload)
    shell = _class(classes, "moShell_c")
    comp = _class(classes, "moCompFace_c")
    chooser = _class(classes, "moPerBodyChooserData_c")
    require(len(payload) - shell == 2619 and _record(names, FEATURES[2], 35).offset == shell + 15
            and _record(names, FEATURES[1], 33).offset < chooser < shell, "The selected Shell record does not own that chooser")
    owners = [scalar for scalar in scalars if scalar.object_id == 34]
    require(len(owners) == 1 and owners[0].offset == shell + THICKNESS_FIELDS[0]
            and any(name.offset == owners[0].name_offset and name.value == "D1" for name in names),
            "Missing driving D1 on the measured Shell")
    thickness = owners[0].value
    require(isfinite(thickness) and 0 < thickness < .01 and near(feature.get("thickness", 0) / 1000, thickness)
            and all(near(unpack_from("<d", payload, shell + at)[0], thickness) for at in THICKNESS_FIELDS),
            "The Shell's thickness records disagree")
    stamp = _selector(payload, shell, comp, chooser, 33)
    selected = _bound_cap(streams[PARTITION], 33, stamp, 35, thickness)
    feature["faces"] = [selected]
    feature[ANNOTATION] = {"point": selected, "pad_id": 33, "shell_id": 35, "reversed": True}
    tree["errors"] = [item for item in tree["errors"] if not (
        item.get("where") == FEATURES[2] and str(item.get("error", "")).startswith("removed-face samples withheld:"))]
