# SPDX-License-Identifier: LGPL-2.1-or-later
"""Edit the measured partial revolve serialized by the linked native rebuild."""

from collections import Counter
from math import isfinite
from struct import error as StructError

from . import native_full_revolve_geometry as early
from . import native_full_revolve_topology as topology
from . import native_partial_revolve_geometry as partial
from .native_partial_revolve_geometry import require


PRIMARY_BYTES, DELTA_BYTES = 7746, 1220
PRODUCER, AXIS_REVISION, TRANSMISSION = (31, 1795908433), 151, 16
BODY_MATCH, BODY_TIME = 2639, 114
DOWNSTREAM = (0, 2098540455, 31293338, 0, 0, 0)
FACE_REVISIONS = {
    early.START: 47, early.END: 46, (74, 2): 49, (74, 3): 50,
    (74, 4): 51, (74, 5): 52, (74, 6): 48,
}
FACE_NODES = {(74, 2): 43, (74, 3): 124, (74, 4): 129, (74, 5): 133, (74, 6): 41,
              early.START: 96, early.END: 132}


def _slot(ordinary):
    # An additional body attribute introduces two declarations before the BRep.
    return ordinary + 2 if ordinary >= 38 else ordinary


def _ref(graph, identity, field):
    return topology.reference(graph, identity, field)


def _check_structure(graph):
    expected = Counter(partial.NODE_KINDS) + Counter({79: 1, 80: 1, 81: 1})
    require(graph.schema_name == partial.SCHEMA and not graph.footer
            and Counter(node.kind for node in graph.nodes.values()) == expected
            and len(graph.nodes) == 202 and set(graph.schemas) == set(expected),
            "Expected the 202-node native rebuilt rounded revolve")
    require(_ref(graph, 1, "body") == 2 and _ref(graph, 2, "shell") == 6
            and topology.value(graph, 2, "body_type") == 1 and _ref(graph, 6, "face") == 41
            and _ref(graph, 47, "front_face") == 41, "Wrong native rebuilt body or shell")
    require(all(_ref(graph, _slot(vertex), "point") == _slot(point)
                for vertex, point in partial.VERTEX_POINTS.items())
            and all(_ref(graph, _slot(edge), "curve") == _slot(curve)
                    for edge, curve in partial.EDGE_CURVES.items()), "Wrong native rebuilt geometry links")
    visited = set()
    for index, (face, surface, loop, sense, edges, vertices, signs) in enumerate(partial.FACES):
        face, surface, loop = map(_slot, (face, surface, loop))
        previous = _slot(partial.FACES[index - 1][0]) if index else 0
        following = _slot(partial.FACES[index + 1][0]) if index + 1 < len(partial.FACES) else 0
        require(_ref(graph, face, "surface") == surface and _ref(graph, surface, "owner") == face
                and _ref(graph, face, "shell") == 6 and _ref(graph, face, "front_shell") == 47
                and _ref(graph, face, "loop") == loop and _ref(graph, loop, "face") == face
                and _ref(graph, loop, "next") == 0 and _ref(graph, face, "previous") == previous
                and _ref(graph, face, "next") == following and topology.value(graph, face, "sense") == sense,
                "The rebuilt native cap or swept wall differs")
        first = fin = _ref(graph, loop, "fin")
        for edge, vertex, sign in zip(edges, vertices, signs, strict=True):
            peer, following = _ref(graph, fin, "other"), _ref(graph, fin, "forward")
            require(fin not in visited and _ref(graph, fin, "loop") == loop
                    and _ref(graph, fin, "edge") == _slot(edge) and _ref(graph, fin, "vertex") == _slot(vertex)
                    and topology.value(graph, fin, "sense") == sign and _ref(graph, peer, "other") == fin
                    and _ref(graph, peer, "edge") == _slot(edge) and _ref(graph, following, "backward") == fin,
                    "A native rebuilt revolve fin lost its edge, vertex or orientation")
            visited.add(fin)
            fin = following
        require(fin == first, "A native rebuilt revolve loop does not close")
    require(len(visited) == 30, "Expected all 30 rebuilt revolve fins")


def _automation_links(graph, automation):
    links = set()
    for identity, node in graph.nodes.items():
        for spec, value in zip(graph.schemas[node.kind].fields, node.values, strict=True):
            field, encoding, *_ = spec
            if encoding != "p" or value is None:
                continue
            references = enumerate(value) if isinstance(value, list) else ((None, value),)
            for index, pointer in references:
                if identity in automation or pointer.target in automation:
                    require(pointer.long_quotient is None, "Unexpected long pointer in the body automation records")
                    if pointer.target:
                        links.add((identity, field, index, pointer.target))
    return links


def _check_automation(graph):
    value = topology.value
    automation = (17, 20, 194)
    require(tuple((graph.nodes[key].kind, graph.nodes[key].length) for key in automation)
            == ((80, 2), (79, 22), (81, 2))
            and value(graph, 17, "type_id") == 9000
            and value(graph, 17, "fields") == [9, 1]
            and value(graph, 17, "actions") == [0, 0, 0, 0, 3, 6, 0, 0]
            and value(graph, 17, "legal_owners") == [0, 0, 1] + [0] * 13
            and value(graph, 20, "string") == "BODY_AUTOMATION_2_2001"
            and value(graph, 194, "node_id") == 161,
            "Expected the measured empty native body automation definition")
    require(_automation_links(graph, set(automation)) == {
        (15, "next", None, 17), (17, "next", None, 19), (17, "identifier", None, 20),
        (40, "entries", 9, 194), (193, "previous", None, 194), (194, "definition", None, 17),
        (194, "owner", None, 2), (194, "next", None, 193), (194, "previous", None, 195),
        (195, "next", None, 194),
    }, "The native rebuilt automation attribute or its list bindings differ")


def _check_epoch(graph, producer, axis_revision):
    require(tuple(producer) == PRODUCER and axis_revision == AXIS_REVISION,
            "The source history has unexpected revolve producer or axis revision")
    value = topology.value
    highest = value(graph, 2, "highest_node_id")
    require(value(graph, 1, "current_id") == value(graph, 1, "highest_id") == TRANSMISSION
            and highest in (164, 166) and early._highest_attribute_id(graph) == highest,
            "Unexpected native rebuilt allocation")
    body = topology.attributes(graph, 2)
    require(body["BODY_AUTOMATION_2_2001"] == body["BODY_RECIPE_2001"] == []
            and body["ENT_TIME_STAMP_2001"] == [[BODY_TIME]] and body["BODY_MATCH"] == [[BODY_MATCH]]
            and body["LAST_BODY_MODIFYING_FEATURE_ID"] == [[producer[0]]]
            and body["ATOM_ID_2001"] == [[101]] and body["SWIMPLICITBODYNAME_ID_U"] == [list(b"Revolve1")],
            "Unexpected native rebuilt body producer, clock or automation")
    _check_automation(graph)
    for role, owner in FACE_NODES.items():
        attrs = topology.attributes(graph, owner)
        identity = [role[0], *producer, 0, role[1]]
        if role[0] == 40:
            identity.append(0)
        unchanged = ((BODY_MATCH + early.FACE_EPOCH_OFFSETS[role]) << 16) | axis_revision
        require(attrs["FACE_ID_2001"] == [identity, [FACE_REVISIONS[role], 0]]
                and attrs["DOWNSTREAM_FACE_ID"] == [list(DOWNSTREAM)] and attrs["SWEntUnchanged"] == [[unchanged]],
                "The native rebuilt face lost its original producer or sketch/axis epoch")


def _check_geometry(graph, degrees):
    partial._check_sweep(degrees)
    for identity, kind, field, expected in (*partial._measured_motion(degrees), *partial._static_geometry()):
        actual = partial._value(graph, _slot(identity), kind, field)
        differences = (tuple(a - b for a, b in zip(actual, expected, strict=True))
                       if isinstance(expected, tuple) else (actual - expected,))
        require(all(isfinite(value) and abs(value) < 3e-12 for value in differences),
                f"Unexpected native rebuilt revolve orientation at {identity}.{field}")


def _qualified_source(payload, degrees, *, producer, axis_revision):
    codec, xt = early._tools()
    raw, split = partial._unframe(payload, 0, "partition", PRIMARY_BYTES)
    if split < len(payload):
        _, end = partial._unframe(payload, split, "deltas", DELTA_BYTES)
        require(end == len(payload), "Unexpected trailing rebuilt native data")
    graph = codec["decode"](xt, raw)
    require(graph.encode(xt) == raw, "The native rebuilt graph failed typed round-trip")
    _check_structure(graph)
    _check_epoch(graph, producer, axis_revision)
    _check_geometry(graph, degrees)
    return codec, xt, graph, split


def write_native_202_partial_partition(payload, before_deg, after_deg, *, producer, axis_revision,
                                        primary_only=False):
    """Retarget the measured native rebuild while keeping its automation attribute."""
    try:
        codec, xt, graph, split = _qualified_source(payload, before_deg, producer=producer, axis_revision=axis_revision)
        partial._check_sweep(after_deg)
        if before_deg == after_deg:
            return payload[:split] if primary_only else payload
        for identity, kind, field, value in partial._measured_motion(after_deg):
            graph.set_value(partial._node(graph, _slot(identity), kind), field, list(value))
        _check_geometry(graph, after_deg)
        primary = graph.encode(xt)
        require(len(primary) == PRIMARY_BYTES and codec["decode"](xt, primary).nodes == graph.nodes,
                "The edited native rebuilt primary failed typed readback")
        return partial._frame(primary)
    except (AttributeError, IndexError, KeyError, StructError, TypeError) as error:
        raise ValueError("Unsupported rebuilt native partial revolve geometry") from error
