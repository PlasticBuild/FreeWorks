# SPDX-License-Identifier: LGPL-2.1-or-later
"""Resolve a measured three-face up-to-vertex reference against the saved body graph."""
from itertools import permutations
from struct import error as StructError, unpack_from

from ..native_body_position import codecs, require
from ..native_cylinder_2022_parasolid import split_partition
from ..native_full_revolve_topology import reference, value, walk
from ..sw2fc import xt
from .operations import _reference_frame


def selection(history, marker):
    """Read the three counted producer references and the stored selected point."""
    require(_reference_frame(history, marker) == 3, "Expected three incident face references")
    gap = b"\xff" * 4 + bytes(4)
    cursor = marker + 18
    paths = []
    gaps = 0
    for index in range(3):
        if index and history[cursor:cursor + 8] == gap:
            cursor += 8
            gaps += 1
        token, klass, feature, stamp, ordinal = unpack_from("<5I", history, cursor)
        require(token in (0x810a, 0x8196, 0x8101, 0x8191) and klass == 0x01068103,
                "Unexpected vertex face-selection record")
        paths.append((feature, stamp, ordinal))
        cursor += 20
    require(gaps == 1 and cursor == marker + 86, "Unexpected vertex-selection framing")
    prefixes = [size for size in (12,16)
                if history[cursor:cursor+size+12] == bytes(size) + b"\xb0\x36" + bytes(6) + b"\x01" + bytes(3)]
    require(len(prefixes) == 1, "Unrecognized native point-cache record")
    xyz_offset = cursor + prefixes[0] + 12
    require(history[xyz_offset+24:xyz_offset+30] == b"\0\0\x01\0\0\0", "Missing point-cache trailer")
    return paths, xyz_offset, unpack_from("<3d", history, xyz_offset)


def source_features(tree):
    if not tree:
        return None
    features = [f for f in tree.get("features",()) if f.get("kind") != "plane"]
    if len(features) != 6:
        return None
    sketches, pads = features[::2], features[1::2]
    if any(f.get("type") != "ProfileFeature" or f.get("parents") != ["Front Plane"]
           or f.get("suppressed") for f in sketches):
        return None
    if any(f.get("type") != "Extrusion" or f.get("operation") != "join" or f.get("reverse")
           or f.get("both_directions") or f.get("draft") or f.get("suppressed") or f.get("thin")
           or f.get("start") not in (None,0) for f in pads):
        return None
    if [f.get("end") for f in pads] != ["blind", "blind", "up_to_vertex"]:
        return None
    if any(f["parents"] != [sk["name"]] + ([pads[i-1]["name"]] if i else [])
           for i,(sk,f) in enumerate(zip(sketches,pads))):
        return None
    return pads


def driving_cap(incident, paths):
    """Match the three stored selectors to distinct incident faces, including their merged aliases."""
    require(len(incident) == len(paths) == 3, "Expected three incident native faces")
    caps = set()
    for faces in permutations(incident):
        matches = []
        for producers, selector in zip(faces, paths):
            owners = [p for p in producers if (p[1], p[2], p[4]) == selector]
            if len(owners) != 1:
                break
            matches.append(owners[0])
        if len(matches) == 3:
            caps.update(tuple(p) for p in matches if p[0] in (40, 81) and p[4] == 1)
    require(len(caps) == 1, "Native incident faces do not resolve to one driving cap")
    return caps.pop()


def annotate(tree, history, names, partition):
    pads = source_features(tree)
    if not pads:
        return
    label = "sldprt:feature-input:point-ref:"
    tag = pads[-1].get("vertex_ref","")
    if not tag.startswith(label) or not tag[len(label):].isdecimal():
        return
    try:
        marker = int(tag[len(label):])
        paths, _, coordinates = selection(history, marker)
        owners = {n.value:n.object_id for n in names if n.object_id is not None}
        earlier = [owners[p["name"]] for p in pads[:2]]
        require([owners[p["name"]] for p in pads] == [34,44,53]
                and set(p[0] for p in paths) == set(earlier), "Unknown vertex producing features")
        raw,_ = split_partition(partition)
        graph = codecs()[1]["decode"](xt, raw)
        require(len(graph.nodes) <= 1000, "Unmeasured vertex stock")
        vertex, = [i for i,n in graph.nodes.items() if n.kind == 18
                   and all(abs(a-b)<1e-12 for a,b in zip(coordinates,value(graph,reference(graph,i,"point"),"pvec")))]
        # A merged plane can retain more than one producer record under the
        # same attribute definition. Native resaves can reverse their order.
        owners_by_face = {}
        for identity, node in graph.nodes.items():
            if node.kind != 81:
                continue
            definition = reference(graph, identity, "definition")
            if value(graph, reference(graph,definition,"identifier"), "string") != "FACE_ID_2001":
                continue
            fields = [f.target for f in value(graph, identity, "fields") if f.target]
            producer = value(graph, fields[0], "values")
            owners_by_face.setdefault(reference(graph, identity, "owner"), []).append(producer)
        incident = []
        for face,node in graph.nodes.items():
            if node.kind != 14:
                continue
            for loop in walk(graph,reference(graph,face,"loop"),"next"):
                first = reference(graph,loop,"fin")
                if any(reference(graph,k,"vertex") == vertex for k in walk(graph,first,"forward")):
                    incident.append(owners_by_face[face])
                    break
        cap = driving_cap(incident, paths)
        driving, = [p for p,ident in zip(pads,earlier) if ident == cap[1]]
        require(abs(coordinates[0]-.010)<1e-12 and abs(coordinates[1]-.010)<1e-12
                and abs(1000*coordinates[2]-driving["depth"])<1e-8, "Unknown vertex or stock direction")
    except (IndexError, KeyError, ValueError, TypeError, StructError):
        return
    pads[-1]["selected_vertex"] = {
        "parent": pads[1]["name"],
        "driving_pad": driving["name"],
        "point_mm": [1000*v for v in coordinates],
        "faces": [list(p) for p in paths],
    }
