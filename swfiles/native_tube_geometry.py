# SPDX-License-Identifier: LGPL-2.1-or-later
"""Move the measured supports of the eight-line, two-loop configured tube."""
from collections import Counter
from hashlib import sha256
from json import dumps
from math import copysign, isfinite, sqrt
from struct import pack

from .native_body_position import codecs, require
from .native_corner_pocket_journal import Journal
from .native_cylinder_2022_parasolid import split_partition
from .native_full_revolve_topology import attributes
from .native_patterned_cut_radius_rollback import frame
from .sw2fc import xt


def _coordinates(values):
    wall, height, width, length = (value / 1000 for value in values)
    require(all(isfinite(v) and v > 0 for v in (wall, height, width, length))
            and 2 * wall < min(height, width), "The tube's hollow rectangle or length is invalid")
    return ((0., length), (0., wall, height-wall, height), (0., -wall, wall-width, -width))


def _journal(delta, graph):
    # The first stored configuration has a real discarded branch. Preserve its
    # high-water mark on disk; the parser follows only the three reachable marks.
    head = Journal.__new__(Journal)
    head.reader = rd = xt._Reader(delta, True)
    xt._header(rd)
    require(head.u16() == 3 and rd.byte() == 255, "Missing tube rollback partition")
    partition, current = rd.ptr(), rd.ptr()
    at = rd.p
    high = head.u32()
    require(head.u16() == 4 and rd.byte() == 255, "Missing tube rollback mark")
    active = head.mark()
    require(current == partition + 1 == active.index, "Unexpected tube rollback links")
    if high != active.identifier:
        require((high, active.identifier) in ((10, 8), (11, 8)), "Unmeasured tube rollback generation")
        delta = delta[:at] + pack(">I", active.identifier) + delta[at+4:]
    journal = Journal(delta, graph.schema_name, graph, expected_marks=3)
    states = tuple(journal.replay())
    require(all(n.type == 101 for n in journal.image_bytes)
            and all(not ({n.type for n in old.values()} - {79, 80, 101}) for old in states[1:]),
            "Unexpected saved geometry before the tube Pad")
    return states[0]


def _role(axis, value):
    matches = [i for i, native in enumerate(axis) if abs(native-value) < 1e-13]
    require(len(matches) == 1, "The native tube support cannot be attributed to one wall")
    return matches[0]


def _unit(delta):
    length = sqrt(sum(value*value for value in delta))
    require(isfinite(length) and length > 0., "Degenerate tube edge")
    return tuple(value * (1. / length) for value in delta)


def _mapped_point(point, roles, before, after):
    return [value if before[i][role] == after[i][role] else after[i][role]
            for i, (value, role) in enumerate(zip(point, roles, strict=True))]


_AXIAL = (90, 91, 92, 93, 214, 215, 216, 217)
_RIMS = tuple(range(218, 226))
# The ordered profile sides each generate an extrusion plane. The two far
# inner walls use their original, oriented rim for the normal and tangent.
_SIDE_NORMALS = {86:(0,-1,0), 87:(0,0,1), 88:(0,1,0), 89:(0,0,-1),
                 208:(0,0,-1), 209:(0,1,0), 210:(0,0,1), 211:(0,-1,0)}


def _frames(state, before, after=None):
    directions = {}
    stored_sweep = None
    for curve in state.values():
        if curve.type != 30 or curve["node_id"] not in _AXIAL + _RIMS:
            continue
        edge = state[curve["owner"]]
        fin = state[edge["fin"]]
        other = state[fin["other"]]
        require(fin["edge"] == edge.index == other["edge"] and other["other"] == fin.index and
                {fin["sense"], other["sense"]} == {"+", "-"}, "Invalid directed tube edge")
        points = {}
        for end in (fin, other):
            point = state[state[end["vertex"]]["point"]]["pvec"]
            if after is not None:
                roles = [_role(axis, val) for axis, val in zip(before, point, strict=True)]
                point = _mapped_point(point, roles, before, after)
            points[end["sense"]] = point
        ident = curve["node_id"]
        directions[ident] = _unit(tuple(p-m for p,m in zip(points["+"], points["-"], strict=True)))
        if ident == 90:
            stored_sweep = tuple(curve["direction"])

    sweep = directions[90]
    require(sweep[0] < 0. and sweep[1:] == (0.,0.) and
            all(directions[k] == sweep for k in _AXIAL), "The eight tube extrusion edges diverge")
    # Early FreeWorks files encode the exact unit extrusion direction at all
    # lengths. Native regenerations can store the reciprocal-normalized value.
    # Keep the source convention across the eight edges and their side planes.
    if stored_sweep == (-1.,0.,0.):
        sweep = stored_sweep
        directions.update((key, sweep) for key in _AXIAL)
    scale = -sweep[0]
    frames = {(key, "direction"): vector for key, vector in directions.items()}
    for ident, normal in _SIDE_NORMALS.items():
        if ident in (210, 211):
            rim = _unit(directions[219 if ident == 210 else 218])
            require(rim[0] == 0., "The original tube profile rim has left its plane")
            normal = (0., -rim[2], rim[1])
            tangent = (1.,0.,0.) if ident == 210 and not normal[1] else tuple(-v for v in rim)
            frames[ident, "x_axis"] = tangent
        frames[ident, "normal"] = tuple(scale*v for v in normal)
    return frames


def _axis_direction(vector):
    axis = max(range(3), key=lambda i: abs(vector[i]))
    return tuple(copysign(1., v) if i == axis else 0. for i,v in enumerate(vector))


def _bindings(graph, state, coords):
    # Verify both boundary loops and each face's feature-owned persistent ID,
    # including its original trimmed edges and the vertices that carry them.
    body, = (n for n in state.values() if n.type == 12)
    faces, supports = [], []
    frames = _frames(state, coords)
    for node in state.values():
        if node.type == 14:
            producer, revision = attributes(graph, node.index)["FACE_ID_2001"]
            require(len(revision) == 2, "Invalid tube face revision")
            loops = []
            index = node["loop"]
            while index and len(loops) < 2:
                loop = state[index]
                require(loop.type == 15 and loop["face"] == node.index, "Wrong tube boundary owner")
                first = current = loop["fin"]
                corners = []
                for _ in range(4):
                    fin = state[current]
                    other = state[fin["other"]]
                    edge = state[fin["edge"]]
                    point = state[fin["vertex"]]
                    require(fin.type == other.type == 17 and fin["loop"] == loop.index and
                            other["other"] == current and other["edge"] == edge.index and
                            state[fin["forward"]]["backward"] == current and edge["owner"] == body.index
                            and point["owner"] == body.index, "Broken tube face boundary")
                    corners.append((edge["node_id"], point["node_id"], fin["sense"]))
                    current = fin["forward"]
                require(current == first and len(set(corners)) == 4, "The tube face must have four distinct edges")
                # SOLIDWORKS can select a different first fin when saving a loop.
                ordered = min(corners[i:] + corners[:i] for i in range(4))
                loops.append((loop["node_id"], ordered))
                index = loop["next"]
            require(not index, "Unexpected third tube face loop")
            faces.append((node["node_id"], producer, node["sense"], sorted(loops)))
        elif node.type in (29, 30, 50):
            owner = state[node["owner"]]
            reverse = {29: "point", 30: "curve", 50: "surface"}[node.type]
            require(owner[reverse] == node.index, "The tube support is not attached to its original owner")
            roles = tuple(_role(axis, value) for axis, value in zip(coords, node["pvec"], strict=True))
            # Each line/plane's complete orientation belongs to its original edge/face.
            vectors = []
            ident = node["node_id"]
            for key in ("direction", "normal", "x_axis"):
                if key not in node.f:
                    continue
                vector = tuple(0. if v == 0 else v for v in node[key])
                if (ident, key) in frames:
                    require(vector == frames[ident, key], "Stale tube plane or oriented edge vector")
                    if key == "x_axis" and ident == 210:
                        vector = (1.,0.,0.)
                    else:
                        vector = _axis_direction(vector)
                vectors.append(vector)
            supports.append((node.type, node["node_id"], owner["node_id"], roles, vectors, node.get("sense")))
    counts = Counter(n.type for n in state.values())
    require([counts[t] for t in (12, 14, 15, 16, 17, 18, 29, 30, 50)] == [1,10,12,24,48,16,16,24,10]
            and not counts.keys() - {12,13,14,15,16,17,18,19,29,30,50,70,74,79,80,81,82,83,98,101},
            "Unmeasured configured tube body or additional saved geometry")
    digest = sha256(dumps([sorted(faces), sorted(supports)], separators=(",", ":")).encode()).hexdigest()
    return digest, {(kind, ident): roles for kind, ident, owner, roles, vectors, sense in supports}


# Both the 2016 configurations and the independently changed 2024 controls
# retain these ten original face producers and the same two-loop incidence.
_BINDING = "415c9b54573131889177f790031a9472c90f0c270d3a037e164e94ae74f572c0"


def rewrite_partition(partition, before_mm, after_mm):
    """Rebuild the saved material from wall, outer height, outer width and length in mm."""
    before, after = _coordinates(before_mm), _coordinates(after_mm)
    primary, tail = split_partition(partition)
    delta, end = split_partition(tail)
    graph = codecs()[1]["decode"](xt, primary)
    require(not end and graph.schema_name in ("SCH_2800209_28002_13006", "SCH_3501256_35102_13006")
            and graph.encode(xt) == primary, "Unmeasured tube partition or Parasolid schema")
    state = _journal(delta, graph)
    signature, roles = _bindings(graph, state, before)
    require(signature == _BINDING, "Unmeasured tube face, curve or native corner binding")
    if before == after:
        return partition
    frames = _frames(state, before, after)
    for node in graph.nodes.values():
        if node.kind not in (29, 30, 50):
            continue
        ident = graph.value(node, "node_id")
        prior = graph.value(node, "pvec")
        target = _mapped_point(prior, roles[node.kind, ident], before, after)
        if target != prior:
            graph.set_value(node, "pvec", target)
        for key in ("direction", "normal", "x_axis"):
            if (ident, key) not in frames:
                continue
            prior = graph.value(node, key)
            # Retain the native signed-zero representation when a component stays zero.
            target = [old if old == v else v for old,v in zip(prior, frames[ident,key], strict=True)]
            if prior != target:
                graph.set_value(node, key, target)
    return frame(graph.encode(xt)) + tail
