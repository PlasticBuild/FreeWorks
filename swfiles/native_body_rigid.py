# SPDX-License-Identifier: LGPL-2.1-or-later
"""Apply a verified rigid pose to the analytic graph of a native body."""

from dataclasses import dataclass
from itertools import product
from math import cos, hypot, isclose, isfinite, sin
from struct import pack, unpack_from
from zlib import compress, decompressobj

from .native_body_mirror import VECTORS, body_geometry
from .native_body_position import SEED, codecs, near, require


IDENTITY = ((1., 0., 0.), (0., 1., 0.), (0., 0., 1.))
ZERO = (0., 0., 0.)


def dot(a, b):
    return sum(x * y for x, y in zip(a, b, strict=True))


@dataclass(frozen=True)
class Pose:
    rows: tuple
    shift: tuple

    def __post_init__(self):
        require(len(self.rows) == 3 and all(len(row) == 3 for row in self.rows)
                and len(self.shift) == 3 and all(isfinite(x) for row in (*self.rows, self.shift) for x in row),
                'Expected a finite three-dimensional rigid pose')
        require(all(isclose(dot(row, other), float(i == j), abs_tol=2e-12, rel_tol=0)
                    for i, row in enumerate(self.rows) for j, other in enumerate(self.rows)),
                'The body transform axes must be orthonormal')
        (ax, ay, az), (bx, by, bz), third = self.rows
        cross = ay * bz - az * by, az * bx - ax * bz, ax * by - ay * bx
        require(isclose(dot(cross, third), 1., abs_tol=2e-12, rel_tol=0),
                'A rigid body pose must preserve orientation')

    def rotate(self, vector):
        return tuple(dot(row, vector) for row in self.rows)

    def rotate_back(self, vector):
        return tuple(dot(column, vector) for column in zip(*self.rows, strict=True))

    def point(self, vector):
        return tuple(value + shift for value, shift in zip(self.rotate(vector), self.shift, strict=True))

    def point_back(self, vector):
        return self.rotate_back(tuple(value - shift for value, shift in zip(vector, self.shift, strict=True)))


def axial_pose(axis, radians, pivot=ZERO):
    require(axis in (0, 1, 2) and isfinite(radians), 'Expected one finite coordinate-axis rotation')
    c, s = cos(radians), sin(radians)
    rows = [list(row) for row in IDENTITY]
    i, j = (axis + 1) % 3, (axis + 2) % 3
    rows[i][i] = rows[j][j] = c
    rows[i][j], rows[j][i] = -s, s
    rows = tuple(tuple(row) for row in rows)
    return Pose(rows, tuple(value - dot(row, pivot) for value, row in zip(pivot, rows, strict=True)))


def envelope(pose, seed=SEED):
    corners = [pose.point(point) for point in product(*((0., value) for value in seed))]
    axes = tuple(zip(*corners, strict=True))
    lower, upper = tuple(map(min, axes)), tuple(map(max, axes))
    mid = tuple((low + high) / 2 for low, high in zip(lower, upper, strict=True))
    half = tuple((high - low) / 2 for low, high in zip(lower, upper, strict=True))
    return (*mid, *upper, *lower, hypot(*half))


def check_geometry(graph, geometry, pose, depth):
    width, height, _ = SEED
    expected_corners = set(product((0., width), (0., height), (0., depth)))
    seen_corners = set()
    axes = (*IDENTITY, *(tuple(-x for x in row) for row in IDENTITY))
    for node in geometry.values():
        position, *directions = VECTORS[node.kind]
        point = pose.point_back(graph.value(node, position))
        if node.kind in (31, 51):
            require(near(point[0], width / 2) and near(point[1], height / 2)
                    and any(near(point[2], z) for z in (0., depth)) and near(graph.value(node, 'radius'), .003),
                    'The native circle or cylinder does not lie on the measured bore')
        else:
            matching = [corner for corner in expected_corners
                        if all(near(a, b) for a, b in zip(point, corner, strict=True))]
            require(len(matching) == 1, 'The native analytic anchor is outside its measured seed corner')
            if node.kind == 29:
                seen_corners.add(matching[0])
        for name in directions:
            vector = pose.rotate_back(graph.value(node, name))
            require(any(all(near(a, b) for a, b in zip(vector, axis, strict=True)) for axis in axes),
                    'The native analytic directions disagree with the body pose')
    require(seen_corners == expected_corners, 'The native solid must retain all eight measured corners')


def read_frame(payload, start, guid):
    require(len(payload) >= start + 36 and payload[start + 4:start + 20] == guid,
            'Missing native rigid body Parasolid frame')
    frame, = unpack_from('<I', payload, start)
    expanded, packed = unpack_from('<II', payload, start + 20)
    end = start + frame + 4
    data_start = start + 28
    require(frame == packed + 32 and end <= len(payload) and 0 < expanded < 500_000
            and payload[data_start + packed:end] == bytes(8), 'Unexpected native rigid body frame')
    inflater = decompressobj()
    raw = inflater.decompress(payload[data_start:data_start + packed], expanded + 1)
    require(inflater.eof and not inflater.unused_data and len(raw) == expanded, 'Invalid native body partition')
    return raw, end


def transform_partition(xt, payload, before, after, *, old_depth=SEED[2], new_depth=SEED[2]):
    _, codec = codecs()
    guid = codec['ZLB_GUID']
    raw, end = read_frame(payload, 0, guid)
    require(raw.startswith(b'PS') and b'TRANSMIT FILE (partition)' in raw[:64],
            'Expected a primary analytic partition')
    if end < len(payload):
        # The original optional kernel deltas contain the source geometry.
        # Emit the new primary graph for native regeneration, as with Move edits.
        deltas, delta_end = read_frame(payload, end, guid)
        require(delta_end == len(payload) and deltas.startswith(b'PS') and b'TRANSMIT FILE (deltas)' in deltas[:64],
                'Unexpected additional data after the native solid')
    graph = codec['decode'](xt, raw)
    bodies = [node for node in graph.nodes.values() if node.kind == 12]
    require(graph.encode(xt) == raw and len(bodies) == 1
            and sum(node.kind == 14 for node in graph.nodes.values()) == 7,
            'Expected one exact seven-face analytic solid')
    geometry = body_geometry(graph, bodies[0])
    require(all(isfinite(depth) and depth > 1e-7 for depth in (old_depth, new_depth)),
            'The native Pad needs a positive finite extrusion')
    check_geometry(graph, geometry, before, old_depth)
    for node in geometry.values():
        position, *directions = VECTORS[node.kind]
        point = before.point_back(graph.value(node, position))
        if old_depth != new_depth and near(point[2], old_depth):
            point = (*point[:2], new_depth)
        moved = after.point(point)
        graph.set_value(node, position, list(moved))
        for field in directions:
            vector = after.rotate(before.rotate_back(graph.value(node, field)))
            graph.set_value(node, field, list(vector))
    check_geometry(graph, geometry, after, new_depth)
    updated = graph.encode(xt)
    require(codec['decode'](xt, updated).nodes == graph.nodes, 'Edited rigid graph failed exact typed readback')
    result = compress(updated, 9)
    return pack('<I', len(result) + 32) + guid + pack('<II', len(updated), len(result)) + result + bytes(8)
