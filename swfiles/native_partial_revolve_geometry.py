# SPDX-License-Identifier: LGPL-2.1-or-later
"""Bounded edit of the measured rounded partial-revolve Parasolid partition."""

from collections import Counter
from functools import lru_cache
from math import cos, isfinite, radians, sin
from pathlib import Path
from runpy import run_path
from struct import pack, unpack_from
from zlib import compress, decompressobj, error as zlib_error


SCHEMA = 'SCH_3501256_35102_13006'
ZLB_GUID = bytes.fromhex('231dd571da8148a2a85898b21b89ef99')
PARTITION = 'Contents/Config-0-Partition'
MAX_FRAME_BYTES = 500_000
PRIMARY_BYTES = 7644
DELTA_BYTES = 1216
EX = (1., 0., 0.)
EY = (0., 1., 0.)
EZ = (0., 0., 1.)
NEG_EX = (-1., 0., 0.)
NEG_EY = (0., -1., 0.)
NEG_EZ = (0., 0., -1.)

NODE_KINDS = {
    12: 1, 13: 2, 14: 7, 15: 7, 16: 15, 17: 30, 18: 10, 19: 2,
    29: 10, 30: 8, 31: 7, 50: 4, 51: 2, 54: 1, 70: 1, 74: 1,
    79: 12, 80: 12, 81: 30, 82: 33, 83: 2, 98: 1, 101: 1,
}
# Shell order, oriented surfaces, and each loop's edge/vertex incidence and fin senses.
FACES = (
    (39, 140, 50, '+', (11, 85, 54, 87), (83, 73, 12, 70), '+--+'),
    (41, 7, 89, '+', (47, 96, 11, 109), (80, 83, 70, 65), '+--+'),
    (122, 42, 121, '+', (120, 101, 47, 111), (77, 80, 65, 57), '+--+'),
    (127, 139, 125, '+', (62, 103, 120, 114), (75, 77, 57, 49), '+--+'),
    (131, 133, 58, '+', (116, 54, 99, 62), (12, 73, 75, 49), '++--'),
    (130, 138, 129, '-', (87, 116, 114, 111, 109), (12, 49, 57, 65, 70), '-----'),
    (94, 145, 92, '+', (85, 96, 101, 103, 99), (83, 80, 77, 75, 73), '+++++'),
)
VERTEX_POINTS = {12: 9, 49: 44, 57: 66, 65: 67, 70: 68, 73: 71,
                 75: 74, 77: 76, 80: 78, 83: 81}
EDGE_CURVES = {11: 8, 47: 43, 54: 117, 62: 118, 120: 119,
               85: 100, 96: 102, 101: 104, 103: 105, 99: 106,
               87: 107, 109: 108, 111: 110, 114: 112, 116: 115}
FACE_PRODUCERS = {
    94: (147, (40, 0, 0, 0)), 130: (150, (40, 0, 1, 0)),
    131: (134, (74, 0, 5)), 127: (159, (74, 0, 4)), 122: (164, (74, 0, 3)),
    41: (171, (74, 0, 2)), 39: (142, (74, 0, 6)),
}


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


@lru_cache(maxsize=1)
def _graph_codec():
    library = Path(__file__).resolve().with_name('native_trial')
    return run_path(str(library / 'parasolid-13006-graph.py'))


def _unframe(payload, start, description, expected_size):
    require(len(payload) >= start + 36, 'Truncated native Parasolid frame')
    size, = unpack_from('<I', payload, start)
    expanded, packed = unpack_from('<II', payload, start + 20)
    end = start + size + 4
    require(payload[start + 4:start + 20] == ZLB_GUID and size == packed + 32 and end <= len(payload)
            and expanded == expected_size and 0 < packed < MAX_FRAME_BYTES
            and payload[end - 8:end] == bytes(8), 'Unmeasured native Parasolid frame metadata')
    decoder = decompressobj()
    try:
        raw = decoder.decompress(payload[start + 28:end - 8], expanded + 1)
    except zlib_error as exc:
        raise ValueError('Invalid compressed native Parasolid frame') from exc
    require(decoder.eof and not decoder.unused_data and len(raw) == expanded,
            'Native Parasolid frame expanded length or checksum differs')
    require(raw.startswith(b'PS\0\0') and f'TRANSMIT FILE ({description})'.encode() in raw[:68],
            'Unexpected native Parasolid transmit type')
    return raw, end


def _frame(raw):
    encoded = compress(raw, 9)
    return pack('<I', len(encoded) + 32) + ZLB_GUID + pack('<II', len(raw), len(encoded)) + encoded + bytes(8)


def _partition_frames(payload):
    primary, split = _unframe(payload, 0, 'partition', PRIMARY_BYTES)
    if split == len(payload):
        return primary, b'', split
    delta, end = _unframe(payload, split, 'deltas', DELTA_BYTES)
    require(end == len(payload), 'Unexpected third native Parasolid frame or trailing bytes')
    return primary, delta, split


def _node(graph, identity, kind):
    node = graph.nodes.get(identity)
    require(node is not None and node.kind == kind, f'Wrong typed revolve node {identity}')
    return node


def _value(graph, identity, kind, field):
    return graph.value(_node(graph, identity, kind), field)


def _ref(graph, identity, kind, field):
    target = getattr(_value(graph, identity, kind, field), 'target', None)
    require(target is not None, f'Wrong native reference at {identity}.{field}')
    return target


def _check_producer(graph, attr, owner, name, kind):
    require(_ref(graph, attr, 81, 'owner') == owner, f'Wrong native {name} owner')
    definition = _ref(graph, attr, 81, 'definition')
    label = _ref(graph, definition, 80, 'identifier')
    require(_value(graph, label, 79, 'string') == name, f'Wrong native {name} definition')
    fields = _value(graph, attr, 81, 'fields')
    return [_value(graph, item.target, kind, 'values') for item in fields if item.target]


def _check_graph_structure(graph):
    require(graph.schema_name == SCHEMA and not graph.footer and set(graph.schemas) == set(NODE_KINDS)
            and Counter(node.kind for node in graph.nodes.values()) == NODE_KINDS,
            'Expected the measured 199-node rounded partial revolve')
    require(_ref(graph, 1, 101, 'body') == 2 and _value(graph, 2, 12, 'body_type') == 1
            and _ref(graph, 2, 12, 'shell') == 6 and _ref(graph, 6, 13, 'face') == FACES[0][0]
            and _ref(graph, 45, 13, 'front_face') == FACES[0][0], 'Wrong native partial solid or shell roster')
    require(all(_ref(graph, vertex, 18, 'point') == point for vertex, point in VERTEX_POINTS.items())
            and all(_ref(graph, edge, 16, 'curve') == curve for edge, curve in EDGE_CURVES.items()),
            'Unexpected revolve edge or vertex ownership')
    visited = set()
    for index, (face, surface, loop, sense, edges, vertices, fin_senses) in enumerate(FACES):
        previous = FACES[index - 1][0] if index else 0
        following = FACES[index + 1][0] if index + 1 < len(FACES) else 0
        require(_ref(graph, face, 14, 'surface') == surface and _ref(graph, face, 14, 'loop') == loop
                and _ref(graph, face, 14, 'shell') == 6 and _ref(graph, face, 14, 'front_shell') == 45
                and _ref(graph, face, 14, 'previous') == previous and _ref(graph, face, 14, 'next') == following
                and _value(graph, face, 14, 'sense') == sense and _ref(graph, loop, 15, 'face') == face
                and _ref(graph, loop, 15, 'next') == 0, f'Wrong native revolve cap or side face {face}')
        first = fin = _ref(graph, loop, 15, 'fin')
        for edge, vertex, fin_sense in zip(edges, vertices, fin_senses, strict=True):
            require(fin not in visited and _ref(graph, fin, 17, 'loop') == loop
                    and _ref(graph, fin, 17, 'edge') == edge and _ref(graph, fin, 17, 'vertex') == vertex
                    and _value(graph, fin, 17, 'sense') == fin_sense,
                    f'Wrong native revolve boundary at fin {fin}')
            visited.add(fin)
            other = _ref(graph, fin, 17, 'other')
            next_fin = _ref(graph, fin, 17, 'forward')
            require(_ref(graph, other, 17, 'other') == fin and _ref(graph, other, 17, 'edge') == edge
                    and _ref(graph, next_fin, 17, 'backward') == fin, 'Revolve edge is not paired or closed')
            fin = next_fin
        require(fin == first, f'Wrong native revolve loop closure {loop}')
    require(len(visited) == 30, 'Expected all thirty native boundary fins')
    analytic_owners = {surface: face for face, surface, *_ in FACES}
    analytic_owners.update((curve, edge) for edge, curve in EDGE_CURVES.items())
    for identity, node in graph.nodes.items():
        if node.kind in (30, 31, 50, 51, 54):
            require(_ref(graph, identity, node.kind, 'owner') == analytic_owners.get(identity)
                    and _value(graph, identity, node.kind, 'sense') == ('-' if identity == 140 else '+'),
                    'Unexpected native revolve analytic owner or orientation')

    for face, (attr, identifiers) in FACE_PRODUCERS.items():
        producer, revision = _check_producer(graph, attr, face, 'FACE_ID_2001', 82)
        require(len(producer) == len(identifiers) + 2 and producer[1] == 31
                and (producer[0], *producer[3:]) == identifiers and len(revision) == 2,
                f'Wrong native revolve provenance at face {face}')
    require(_check_producer(graph, 188, 2, 'LAST_BODY_MODIFYING_FEATURE_ID', 82) == [[31]]
            and _check_producer(graph, 187, 2, 'ATOM_ID_2001', 82) == [[101]], 'Wrong body producer or atom')


def _rotate_y(vector, angle):
    x, y, z = vector
    c, s = cos(radians(angle)), sin(radians(angle))
    return (c*x + s*z, y, -s*x + c*z)


def _measured_motion(angle):
    anchors = {
        7: (50, {'pvec': (.004, 0., 0.)}),
        9: (29, {'pvec': (.004, .010, 0.)}),
        44: (29, {'pvec': (.007, .010, 0.)}),
        66: (29, {'pvec': (.009, .008, 0.)}),
        67: (29, {'pvec': (.009, 0., 0.)}),
        68: (29, {'pvec': (.004, 0., 0.)}),
        107: (30, {'pvec': (.004, .010, 0.)}),
        108: (30, {'pvec': (.004, 0., 0.), 'direction': EX}),
        110: (30, {'pvec': (.009, 0., 0.)}),
        112: (31, {'centre': (.007, .008, 0.), 'normal': EZ, 'x_axis': EX}),
        115: (30, {'pvec': (.007, .010, 0.), 'direction': NEG_EX}),
        133: (50, {'pvec': (.007, .010, 0.)}),
        138: (50, {'pvec': (.007, .008, 0.), 'normal': EZ, 'x_axis': EX}),
    }
    for node, (kind, fields) in anchors.items():
        for field, value in fields.items():
            yield node, kind, field, _rotate_y(value, angle)


def _static_geometry():
    for identity, position in (
        (71, (.004, .010, 0.)), (74, (.007, .010, 0.)), (76, (.009, .008, 0.)),
        (78, (.009, 0., 0.)), (81, (.004, 0., 0.)),
    ):
        yield identity, 29, 'pvec', position
    for identity, position, direction in (
        (100, (.004, .010, 0.), NEG_EY), (102, (.004, 0., 0.), EX),
        (104, (.009, 0., 0.), EY), (106, (.007, .010, 0.), NEG_EX),
    ):
        yield identity, 30, 'pvec', position
        yield identity, 30, 'direction', direction
    yield 107, 30, 'direction', NEG_EY
    yield 110, 30, 'direction', EY
    for identity, height, radius in ((8, 0., .004), (43, 0., .009), (117, .010, .004),
                                     (118, .010, .007), (119, .008, .009)):
        yield identity, 31, 'centre', (0., height, 0.)
        yield identity, 31, 'normal', NEG_EY
        yield identity, 31, 'x_axis', NEG_EZ
        yield identity, 31, 'radius', radius
    yield 105, 31, 'centre', (.007, .008, 0.)
    yield 105, 31, 'normal', EZ
    yield 105, 31, 'x_axis', EX
    for identity in (105, 112):
        yield identity, 31, 'radius', .002
    for identity, normal, basis in ((7, NEG_EY, NEG_EZ), (133, EY, EZ), (145, EZ, EX)):
        yield identity, 50, 'normal', normal
        yield identity, 50, 'x_axis', basis
    yield 145, 50, 'pvec', (.007, .008, 0.)
    for identity, radius in ((42, .009), (140, .004)):
        yield identity, 51, 'pvec', (0., -.003, 0.)
        yield identity, 51, 'axis', NEG_EY
        yield identity, 51, 'radius', radius
        yield identity, 51, 'x_axis', NEG_EZ
    yield 139, 54, 'centre', (0., .008, 0.)
    yield 139, 54, 'axis', NEG_EY
    yield 139, 54, 'major_radius', .007
    yield 139, 54, 'minor_radius', .002
    yield 139, 54, 'x_axis', NEG_EZ


def _check_sweep(angle):
    require(isfinite(angle) and 180 < angle < 270, 'Expected a finite partial revolve strictly between 180 and 270 degrees')


def _check_geometry(graph, angle):
    entries = (*_measured_motion(angle), *_static_geometry())
    for identity, kind, field, expected in entries:
        actual = _value(graph, identity, kind, field)
        differences = (tuple(abs(a - b) for a, b in zip(actual, expected, strict=True))
                       if isinstance(expected, tuple) else (abs(actual - expected),))
        require(all(isfinite(value) and value < 3e-12 for value in differences),
                f'Unexpected revolve geometry or supplied angle at {identity}.{field}')


def write_partial_partition(payload, before_deg, after_deg, *, primary_only=False):
    """Retarget the measured partial geometry with its kernel delta optional."""
    from .sw2fc import xt

    _check_sweep(before_deg)
    _check_sweep(after_deg)
    primary, _, split = _partition_frames(payload)
    graph_codec = _graph_codec()
    graph = graph_codec['decode'](xt, primary)
    require(graph.encode(xt) == primary, 'Shipped graph codec cannot round-trip this primary frame')
    _check_graph_structure(graph)
    _check_geometry(graph, before_deg)
    if before_deg == after_deg:
        return payload[:split] if primary_only else payload
    for identity, kind, field, value in _measured_motion(after_deg):
        graph.set_value(_node(graph, identity, kind), field, list(value))
    result = graph.encode(xt)
    require(len(result) == PRIMARY_BYTES and graph_codec['decode'](xt, result).nodes == graph.nodes,
            'Edited partial revolve partition failed typed readback')
    return _frame(result) if primary_only else _frame(result) + payload[split:]
