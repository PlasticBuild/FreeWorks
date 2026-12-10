# SPDX-License-Identifier: LGPL-2.1-or-later
"""Rewrite the measured patterned-fillet rollback geometry from source bytes."""

from math import isclose, nextafter
from struct import pack, pack_into, unpack_from
from zlib import compress, decompressobj

from .native_patterned_cut_layout import DEFAULT_LAYOUT


GUID = bytes.fromhex("231dd571da8148a2a85898b21b89ef99")
SCHEMA = b"SCH_3501256_35102_13006"
DESCRIPTION = b": TRANSMIT FILE (deltas) created by modeller version 3501256"
HEADER = b"PS\0\0\0<" + DESCRIPTION + pack(">I", len(SCHEMA)) + SCHEMA
RAW_SIZE = 9623
# Bore index and following owner from the independently measured delta layout.
CIRCLES = (
    (1808, 0, "0033006f"),
    (1912, 2, "0033006e"),
    (2016, 1, "0032ff00"),
    (6868, 1, "00510000"),
    (8802, 2, "00510000"),
)
CYLINDERS = (
    (3492, 1, False, "00100038"),
    (6788, 1, True, "0033006e"),
    (8722, 2, True, "0033006f"),
)
RADIUS_FIELDS = tuple(sorted(row[0] for row in (*CIRCLES, *CYLINDERS)))
# The XY pair precedes the radius in each owned circle and cylinder.
BORE_CENTER_FIELDS = (
    *((offset - 48, index) for offset, index, _owner in CIRCLES),
    *((offset - 72, index) for offset, index, _upper, _owner in CYLINDERS),
)
NEGATIVE_UNIT_Z = (-1., nextafter(-1., 0.))
OUTER_DEPTH_CARRIERS = (
    (322, 43, 64, "0010ff00"),
    (1522, 45, 64, "000e0057"),
    (2185, 43, 56, "00520000"),
    (5010, 43, 64, "00320069"),
    (5114, 43, 56, "00510000"),
)
DEPTH_FIELDS = (
    *(offset for offset, _kind, _end, _owner in OUTER_DEPTH_CARRIERS),
    *(offset - 32 for offset, _index, _owner in CIRCLES),
    *(offset - 56 for offset, _index, upper, _owner in CYLINDERS if upper),
)
LOWER_OUTER_CARRIERS = ((3070, '00510000'), (5533, '00460006'), (7344, '00460006'), (9278, '00460006'))
OUTER_RADIUS_FIELDS = (378, 1554, 5066, *(offset for offset, _owner in LOWER_OUTER_CARRIERS))


def require(value, reason):
    if not value:
        raise ValueError(reason)


def inspect_delta(raw, radius_m, layout=DEFAULT_LAYOUT):
    layout.check_radius(radius_m)
    require(len(raw) == RAW_SIZE and raw.startswith(HEADER), "Unmeasured patterned-fillet rollback frame")
    bores = layout.bores
    for offset, index, owner in CIRCLES:
        point = unpack_from(">3d", raw, offset - 48)
        expected = (*bores[index], layout.depth)
        require(all(isclose(a, b, abs_tol=1e-14, rel_tol=0) for a, b in zip(point, expected, strict=True))
                and raw[offset - 24:offset - 8] == bytes(16)
                and unpack_from('>d', raw, offset - 8)[0] in NEGATIVE_UNIT_Z
                and raw[offset + 8:offset + 36] == pack(">3d", -1., 0., -0.) + bytes.fromhex(owner),
                f"Unexpected rollback circle framing at {offset}")
    for offset, index, upper, owner in CYLINDERS:
        point = unpack_from(">3d", raw, offset - 72)
        expected = (*bores[index], layout.depth if upper else 0.)
        require(raw[offset - 73] == 43
                and all(isclose(a, b, abs_tol=1e-14, rel_tol=0) for a, b in zip(point, expected, strict=True))
                and raw[offset - 48:offset] == pack(">6d", 0., 0., 1., 1., 0., -0.)
                and raw[offset + 8:offset + 12] == bytes.fromhex(owner),
                f"Unexpected rollback cylinder framing at {offset}")
    values = [unpack_from(">d", raw, offset)[0] for offset in RADIUS_FIELDS]
    require(len(set(values)) == 1 and isclose(values[0], radius_m, rel_tol=0, abs_tol=1e-15),
            "The eight rollback geometry radii contradict the driving radius")
    return values[0]


def inspect_outer_depth(raw, layout):
    """Qualify the additional outer-wall and cap carriers in the delta frame."""
    for offset, kind, end, owner in OUTER_DEPTH_CARRIERS:
        x, y, height = unpack_from('>3d', raw, offset - 16)
        require((x, y) == (0., 0.) and isclose(height, layout.depth, abs_tol=1e-14, rel_tol=0)
                and raw[offset - 17] == kind and raw.startswith(bytes.fromhex(owner), offset + end),
                f'Unexpected rollback outer cap centre at {offset}')
        if kind == 45:
            require(raw[offset + 8:offset + 24] == pack('>2d', -0., -0.)
                    and unpack_from('>d', raw, offset + 24)[0] in NEGATIVE_UNIT_Z
                    and raw[offset + 40:offset + 64] == pack('>3d', -1., 0., 0.),
                    'Unexpected rollback outer cap circle frame')
            bound_radius = unpack_from('>d', raw, offset + 32)[0]
        else:
            require(raw[offset + 8:offset + 56] == pack('>6d', 0., 0., 1., 1., 0., -0.),
                    'Unexpected rollback outer cap frame axes')
            bound_radius = unpack_from('>d', raw, offset + 56)[0] if end == 64 else layout.outer
        require(isclose(bound_radius, layout.outer, abs_tol=1e-14, rel_tol=0),
                'The rollback outer radius disagrees with the boss')


def inspect_outer_radius(raw, layout):
    """Bind the top and bottom outer-radius records to the original boss."""
    inspect_outer_depth(raw, layout)
    for offset, owner in LOWER_OUTER_CARRIERS:
        require(raw[offset - 73] == 43 and
                raw[offset - 72:offset] == pack('>9d', 0., 0., 0., 0., 0., 1., 1., 0., -0.) and
                raw.startswith(bytes.fromhex(owner), offset + 8) and
                isclose(unpack_from('>d', raw, offset)[0], layout.outer, abs_tol=1e-14, rel_tol=0),
                f'Unexpected rollback lower outer-wall radius at {offset}')


def rewrite_delta(raw, before_m, after_m, layout, target):
    inspect_delta(raw, before_m, layout)
    target.check_radius(after_m)
    old_centers, new_centers = layout.bores, target.bores
    depth_changed = layout.depth != target.depth
    outer_changed = layout.outer != target.outer
    if before_m == after_m and old_centers == new_centers and not (depth_changed or outer_changed):
        return raw
    result = bytearray(raw)
    if before_m != after_m:
        for offset in RADIUS_FIELDS:
            pack_into(">d", result, offset, after_m)
    if old_centers != new_centers:
        for offset, index in BORE_CENTER_FIELDS:
            for axis, (old, new) in enumerate(zip(old_centers[index], new_centers[index], strict=True)):
                if old != new:
                    pack_into('>d', result, offset + 8 * axis, new)
    if depth_changed or outer_changed:
        inspect_outer = inspect_outer_radius if outer_changed else inspect_outer_depth
        inspect_outer(raw, layout)
    if depth_changed:
        for offset in DEPTH_FIELDS:
            pack_into('>d', result, offset, target.depth)
    if outer_changed:
        for offset in OUTER_RADIUS_FIELDS:
            pack_into('>d', result, offset, target.outer)
    if depth_changed or outer_changed:
        inspect_outer(result, target)
    inspect_delta(result, after_m, target)
    return bytes(result)


def frames(payload, *, variable=False):
    """Read the qualified primary graph and optional native rollback frame."""
    out = []
    start = 0
    while start < len(payload):
        require(start <= len(payload) - 36 and payload[start + 4:start + 20] == GUID,
                "Unknown partition compression frame")
        length, = unpack_from("<I", payload, start)
        expanded, encoded = unpack_from("<2I", payload, start + 20)
        stop = start + 4 + length
        valid_size = 0 < expanded <= 65536 if variable else expanded in (7060, RAW_SIZE)
        require(length == 32 + encoded and stop <= len(payload) and payload[stop - 8:stop] == bytes(8)
                and valid_size and len(out) < 2, "Invalid native partition frame lengths")
        decoder = decompressobj()
        raw = decoder.decompress(payload[start + 28:stop - 8], expanded + 1)
        require(len(raw) == expanded and decoder.eof and not decoder.unused_data, "Invalid native partition frame body")
        out.append((start, stop, raw))
        start = stop
    if variable:
        require(out and not out[0][2].startswith(HEADER) and (len(out) == 1 or out[-1][2].startswith(HEADER)),
                "Expected a primary solid graph and at most one native rollback frame")
    else:
        require(len(out) == 2 and [len(frame[2]) for frame in out] == [7060, RAW_SIZE],
                "Expected a primary graph and measured patterned-fillet rollback frame")
    return out


def frame(raw):
    encoded = compress(raw, 9)
    return pack("<I", len(encoded) + 32) + GUID + pack("<2I", len(raw), len(encoded)) + encoded + bytes(8)



