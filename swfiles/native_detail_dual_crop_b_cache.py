# SPDX-License-Identifier: LGPL-2.1-or-later
"""Generate the measured B11 view cache from the qualified B12 model arc."""

from dataclasses import dataclass
from hashlib import sha256
from math import asin, atan2, cos, floor, hypot, pi, sin, sqrt
from struct import pack, pack_into, unpack, unpack_from


STOCK_SHA = "e2e8f35da3a0b08f02bd72da1da1f15e19d7712b5b900924112e0dc1407eac30"
ARC = 26952
OUTLINE = 27833
STOCK_ARC_COUNT = 29
STOCK_OUTLINE_COUNT = 771
VIEW_SCALE = 4.0
SAGITTA = 2e-7
POINT_SIZE = 24


@dataclass(frozen=True)
class CacheDraft:
    result: bytes
    old_span: tuple[int, int]
    new_span: tuple[int, int]
    arc_count: int
    outline_count: int
    arc_center_x: float
    arc_endpoints: tuple[tuple[float, float, float], tuple[float, float, float]]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def binary32(value):
    return unpack("<f", pack("<f", value))[0]


def point_rows(data, offset, count):
    require(unpack_from("<I", data, offset)[0] == count, "Unqualified measured B view run count")
    end = offset + 4 + count * POINT_SIZE
    rows = tuple(tuple(value / VIEW_SCALE for value in coordinate)
                 for coordinate in unpack_rows(data[offset + 4:end]))
    return rows, end


def unpack_rows(data):
    return tuple(unpack_from("<3d", data, at) for at in range(0, len(data), POINT_SIZE))


def write_rows(rows):
    return pack("<I", len(rows)) + b"".join(pack("<3d", *(value * VIEW_SCALE for value in row)) for row in rows)


def clip_entry(outside, inside, center_x, radius):
    """Intersect an existing model chord with the analytic parent crop in model units."""
    dx, dy = inside[0] - outside[0], inside[1] - outside[1]
    vx, vy = outside[0] - center_x, outside[1]
    a = dx * dx + dy * dy
    b = 2 * (vx * dx + vy * dy)
    c = vx * vx + vy * vy - radius * radius
    require(a > 0 and c > 0 and b * b > 4 * a * c, "Missing unique B crop chord crossing")
    step = (-b - sqrt(b * b - 4 * a * c)) / (2 * a)
    require(0 < step < 1, "B crop crossing falls outside the model chord")
    return outside[0] + step * dx, outside[1] + step * dy, 0.0


def clipped_model_arc(source, center_x, radius):
    require(all(z == 0.0 for _, _, z in source), "B model arc left the qualified plane")
    kept = [index for index, (x, y, _) in enumerate(source) if hypot(x - center_x, y) < radius]
    require(len(kept) >= 3 and kept == list(range(kept[0], kept[-1] + 1)) and
            0 < kept[0] < kept[-1] < len(source) - 1, "B model arc lacks two bounded crop intersections")
    first, last = kept[0], kept[-1]
    upper = clip_entry(source[first - 1], source[first], center_x, radius)
    lower = clip_entry(source[last + 1], source[last], center_x, radius)
    require(upper[0] == lower[0] and upper[1] == -lower[1] and upper[1] > 0,
            "B crop intersections differ from the measured symmetric model arc")
    quantize = lambda point: tuple(binary32(value) for value in point)
    return (quantize(upper), *source[first:last + 1], quantize(lower)), upper


def sample_crop(center_x, radius, intersection, arc):
    """Tessellate the three split crop segments with the measured angular phase."""
    clip_angle = atan2(intersection[1], intersection[0] - center_x)
    step = 4 * asin(sqrt(SAGITTA / (8 * radius)))
    positive_count = floor(clip_angle / step)
    opposite_count = floor((2 * pi - 2 * clip_angle) / step)
    start = -(clip_angle - positive_count * step)
    exit_angle = 2 * pi - clip_angle

    def point(angle):
        return binary32(center_x + radius * cos(angle)), binary32(radius * sin(angle)), 0.0

    seam = point(start)
    positive = tuple(point(index * step) for index in range(positive_count + 1))
    opposite = tuple(point(clip_angle + index * step) for index in range(1, opposite_count + 1))
    negative = tuple(point(exit_angle + index * step) for index in range(1, positive_count))
    return seam, *positive, arc[0], *opposite, arc[-1], *negative, seam


def model_arc_center(arc):
    """Fit the stored arc descriptor through the clipped endpoint and axis vertex."""
    x, y, _ = arc[0]
    axis_x, axis_y, _ = arc[len(arc) // 2]
    require(len(arc) % 2 == 1 and abs(axis_y) < 1e-15 and axis_x < x, "B arc lacks the measured mid-axis vertex")
    return (axis_x * axis_x - x * x - y * y) / (2 * (axis_x - x))


def rewrite_cache(stock, *, center_x, radius):
    """Replace the two B runs and derived arc descriptor in a qualified stock cache."""
    require(sha256(stock).hexdigest() == STOCK_SHA, "Unqualified source dual-Detail geometry cache")
    require(center_x == -.009 and radius == .0055, "Expected the measured Detail B crop scene")
    require(stock[ARC - 16:ARC] == pack("<4I", 1, 18, 1, 0x301) and
            stock[OUTLINE - 16:OUTLINE] == pack("<4I", 1, 0xFFFFFFFF, 0xFFFFFFFF, 0x301),
            "B view cache records moved")
    old_arc, arc_end = point_rows(stock, ARC, STOCK_ARC_COUNT)
    _, outline_end = point_rows(stock, OUTLINE, STOCK_OUTLINE_COUNT)

    arc, intersection = clipped_model_arc(old_arc, center_x, radius)
    outline = sample_crop(center_x, radius, intersection, arc)
    require(len(arc) == 27 and len(outline) == 739, "Unexpected generated B view projection point counts")
    center = model_arc_center(arc)
    between = bytearray(stock[arc_end:OUTLINE])
    require(len(between) == 181 and between[:9] == b"\x00" + pack("<2I", 1, 12) and
            unpack_from("<3d", between, 33) == tuple(value * VIEW_SCALE for value in old_arc[0]) and
            unpack_from("<3d", between, 57) == tuple(value * VIEW_SCALE for value in old_arc[-1]),
            "Unqualified source B arc descriptor")
    pack_into("<d", between, 9, center * VIEW_SCALE)
    pack_into("<3d", between, 33, *(value * VIEW_SCALE for value in arc[0]))
    pack_into("<3d", between, 57, *(value * VIEW_SCALE for value in arc[-1]))

    region = write_rows(arc) + bytes(between) + write_rows(outline)
    rewritten = stock[:ARC] + region + stock[outline_end:]
    require(len(rewritten) == len(stock) - 816, "Unexpected generated B view cache size")
    return CacheDraft(rewritten, (ARC, outline_end), (ARC, ARC + len(region)), len(arc), len(outline),
                      center, (arc[0], arc[-1]))
