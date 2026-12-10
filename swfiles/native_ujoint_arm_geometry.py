# SPDX-License-Identifier: LGPL-2.1-or-later
"""Source-owned analytic small-bore rewrite for measured Config-28 crank-arm partitions."""

from collections import Counter
from math import isclose, isfinite
from struct import pack, unpack_from

from .native_full_revolve_topology import attributes, reference, value, walk
from .native_partial_revolve_geometry import _frame, _unframe
from .native_patterned_cut_radius_geometry import graph_diff, reader, xt


PARTITION = "Contents/Config-28-Partition"
PROFILE = {12: 1, 13: 2, 14: 9, 15: 14, 16: 20, 17: 40, 18: 12, 19: 2,
           29: 12, 30: 16, 31: 4, 50: 7, 51: 2}
# Expanded active frame -> native modeller, node count, recognized untouched rollback lengths.
LAYOUTS = {
    9769: (3501210, 274, {6519}),
    10271: (3501256, 291, {6955}),
    10290: (3501256, 291, {7228, 7566}),
}
BODY_PRODUCER = [10]
SMALL_BORE_PRODUCER = [74, 10, 839359616, 0, 1]
LARGE_D_BORE_PRODUCER = [74, 8, 839359405, 0, 2]
CAP_PRODUCER = ([74, 6, 839359082, 0, 1], [74, 6, 839359082, 0, 3])
CAP_Y = (0.0, 0.00635)
SMALL_X, LARGE_X, BORE_Z = 0.009525, 0.065475, 0.009525
EPS = 1e-12


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def near(a, b):
    return isclose(a, b, rel_tol=0., abs_tol=EPS)


def vector_near(observed, expected):
    return len(observed) == len(expected) and all(near(a, b) for a, b in zip(observed, expected, strict=True))


def frame_parts(payload):
    require(len(payload) >= 36, "Truncated Config-28 active transmit")
    size, = unpack_from("<I", payload, 20)
    require(size in LAYOUTS, "Unknown crank-arm active transmit width")
    version, count, delta_widths = LAYOUTS[size]
    raw, boundary = _unframe(payload, 0, "partition", size)
    require(len(payload) >= boundary + 36, "Expected the paired Config-28 rollback transmit")
    delta_size, = unpack_from("<I", payload, boundary + 20)
    require(delta_size in delta_widths, "Unknown crank-arm rollback transmit width")
    delta, end = _unframe(payload, boundary, "deltas", delta_size)
    schema = f"SCH_{version}_35102_13006"
    header_description = f": TRANSMIT FILE (deltas) created by modeller version {version}".encode()
    header = b"PS" + pack(">I", len(header_description)) + header_description + pack(">I", len(schema)) + schema.encode()
    require(end == len(payload) and delta.startswith(header), "Crank-arm rollback framing or schema differs")
    graph = reader()["decode"](xt, raw)
    require(graph.schema_name == schema and graph.description == f": TRANSMIT FILE (partition) created by modeller version {version}"
            and graph.max_types == 231 and not graph.footer and len(graph.nodes) == count and graph.encode(xt) == raw,
            "Crank-arm active transmit lost its measured schema or record ownership")
    return raw, graph, delta, boundary


def _producer(graph, face, expected):
    records = attributes(graph, face).get("FACE_ID_2001", [])
    require(len(records) == 2 and records[0] == expected and len(records[1]) == 2 and records[1][1] == 1,
            "Unexpected original crank-arm face producer revision")


def _wall(graph, x, radius, producer):
    candidates = [identity for identity, node in graph.nodes.items() if node.kind == 51 and
                  vector_near(value(graph, identity, "pvec"), [x, 0., BORE_Z])]
    require(len(candidates) == 1, "Expected one cylinder at the original crank-arm bore centre")
    surface, = candidates
    face = reference(graph, surface, "owner")
    require(graph.nodes[face].kind == 14 and reference(graph, face, "surface") == surface and
            vector_near(value(graph, surface, "axis"), [0., 1., 0.]) and
            near(value(graph, surface, "radius"), radius), "Crank-arm cylinder and owning face disagree")
    _producer(graph, face, producer)
    return surface, face


def bore_bindings(graph, radius):
    topology = Counter(node.kind for node in graph.nodes.values() if 12 <= node.kind <= 54)
    require(topology == PROFILE and graph.nodes.get(1) is not None and graph.nodes[1].kind == 101 and
            reference(graph, 1, "body") == 2 and graph.nodes[2].kind == 12 and value(graph, 2, "body_type") == 1,
            "Expected the original nine-face one-solid crank arm")
    body = attributes(graph, 2)
    require(body.get("LAST_BODY_MODIFYING_FEATURE_ID") == [BODY_PRODUCER] and body.get("ATOM_ID_2001") == [[103]]
            and bytes(body.get("SWIMPLICITBODYNAME_ID_U", [[]])[0]) == b"Cut-Extrude2",
            "The original crank-arm body provenance differs")
    wall, small_face = _wall(graph, SMALL_X, radius, SMALL_BORE_PRODUCER)
    _wall(graph, LARGE_X, 0.00635, LARGE_D_BORE_PRODUCER)
    require(attributes(graph, small_face).get("SDL/TYSA_NAME") == ["Face4"],
            "The small cylindrical wall lost its original selected face name")
    circles = []
    loops = tuple(walk(graph, reference(graph, small_face, "loop"), "next"))
    require(len(loops) == 2, "The small through-bore must have two complete circular rims")
    for index, loop in enumerate(loops):
        fin = reference(graph, loop, "fin")
        peer = reference(graph, fin, "other")
        edge = reference(graph, fin, "edge")
        circle = reference(graph, edge, "curve")
        other_loop = reference(graph, peer, "loop")
        cap = reference(graph, other_loop, "face")
        plane = reference(graph, cap, "surface")
        require([graph.nodes[node].kind for node in (loop, fin, peer, edge, circle, other_loop, cap, plane)] ==
                [15, 17, 17, 16, 31, 15, 14, 50] and
                reference(graph, loop, "face") == small_face and reference(graph, fin, "loop") == loop and
                reference(graph, fin, "forward") == reference(graph, fin, "backward") == fin and
                reference(graph, other_loop, "fin") == peer and reference(graph, peer, "forward") == peer and
                reference(graph, peer, "other") == fin and reference(graph, peer, "edge") == edge and
                reference(graph, fin, "vertex") == reference(graph, peer, "vertex") == 0 and
                reference(graph, circle, "owner") == edge and reference(graph, plane, "owner") == cap and
                reference(graph, edge, "fin") in (fin, peer) and
                {value(graph, fin, "sense"), value(graph, peer, "sense")} == {"+", "-"} and
                vector_near(value(graph, circle, "centre"), [SMALL_X, CAP_Y[index], BORE_Z]) and
                vector_near(value(graph, circle, "normal"), [0., 1., 0.]) and
                near(value(graph, plane, "pvec")[1], CAP_Y[index]) and
                vector_near(value(graph, plane, "normal"), [0., 1. if index == 0 else -1., 0.]) and
                near(value(graph, circle, "radius"), radius), "Crank-arm circular rim did not bind the original cap")
        _producer(graph, cap, CAP_PRODUCER[index])
        circles.append(circle)
    require(len(set(circles)) == 2, "The two coaxial rims cannot be the same curve")
    return wall, *circles


def resize(payload, before_diameter_mm, after_diameter_mm):
    """Retarget only three source-owned active radius fields and keep rollback bytes exact."""
    require(all(isfinite(diameter) and 4.5 <= diameter <= 6.0
                for diameter in (before_diameter_mm, after_diameter_mm)), "Unsupported crank-arm diameter")
    raw, graph, _, boundary = frame_parts(payload)
    before = before_diameter_mm / 2000
    after = after_diameter_mm / 2000
    owned = bore_bindings(graph, before)
    if before == after:
        return payload
    original = reader()["decode"](xt, raw)
    for identity in owned:
        graph.set_value(graph.nodes[identity], "radius", after)
    encoded = graph.encode(xt)
    reparsed = reader()["decode"](xt, encoded)
    require(len(encoded) == len(raw) and bore_bindings(reparsed, after) == owned
            and set(graph_diff(original, reparsed)) == {(identity, "radius") for identity in owned},
            "The crank-arm edit exceeded its three owned radii")
    return _frame(encoded) + payload[boundary:]
