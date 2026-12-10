# SPDX-License-Identifier: LGPL-2.1-or-later
"""Compose the measured Detail A geometry cache from its unchanged circular model."""

from dataclasses import dataclass
from hashlib import sha256
from math import cos, dist, hypot, sin, tau
from struct import pack, pack_into, unpack_from

from .native_detail_dual_crop_b_cache import binary32, clip_entry, point_rows, require, sample_crop, write_rows


SOURCE_CACHES = {
    "f819b6676039c3504b1d5ab8cf9bad086a3d33f5a4a1e13aa4e2f3b8fe20679a",
    "4be81d59e83ca1fb6b47f94b317858b2cf683cb30bebabbb50acdbf20f9f7309",
    "5f4e0fe388aeec6d4a370ee2a3c4d7b8774623f8178f4b1d9d5a8e4e5d4095fb",
}
ARC = 3886
SAMPLE_COUNT = 134
MODEL_RADIUS = .01
CROP_CENTER_X = .008
DETAIL_SCALE = 4.
RECORD_LAYOUTS = {15: (19, 863), 16: (21, 891)}
ARC_OWNER = pack("<4I", 2, 18, 1, 0x301)
SECOND_ARC_OWNER = pack("<d", -1.0)[-4:] + pack("<3I", 18, 1, 0x301)
OUTLINE_OWNER = pack("<4I", 1, 0xFFFFFFFF, 0xFFFFFFFF, 0x301)
DESCRIPTOR = b"\x00" + pack("<2I", 1, 12)


@dataclass(frozen=True)
class ViewCache:
    positive_arc: tuple
    negative_arc: tuple
    outline: tuple
    first_descriptor: bytes
    second_descriptor: bytes
    end: int


def point_sample(index):
    angle = index * tau / SAMPLE_COUNT
    return binary32(MODEL_RADIUS * cos(angle)), binary32(MODEL_RADIUS * sin(angle)), 0.0


def crop_geometry(paper_radius_mm):
    arc_count, outline_count = RECORD_LAYOUTS[paper_radius_mm]
    radius = paper_radius_mm / 2000
    inside = tuple(point_sample(index) for index in range(arc_count - 1))
    outside = point_sample(arc_count - 1)
    require(all(hypot(x - CROP_CENTER_X, y) < radius for x, y, _ in inside) and
            hypot(outside[0] - CROP_CENTER_X, outside[1]) > radius,
            "Model outline does not cross the measured crop chord")
    crossing = clip_entry(outside, inside[-1], CROP_CENTER_X, radius)
    positive = (*inside, tuple(binary32(value) for value in crossing))
    negative = tuple((x, -y if y else 0., z) for x, y, z in reversed(positive))
    outline = sample_crop(CROP_CENTER_X, radius, crossing, (positive[-1], negative[0]))
    require(len(outline) == outline_count, "Unexpected crop outline tessellation count")
    return positive, negative, outline


def arc_center(points):
    """Find the centre fitted through the stored first, middle and last points."""
    start, middle, end = points[0], points[len(points) // 2], points[-1]
    dx, dy = (middle[i] - start[i] for i in (0, 1))
    ex, ey = (end[i] - start[i] for i in (0, 1))
    a, b = dx * dx + dy * dy, ex * ex + ey * ey
    cross = 2 * (dx * ey - dy * ex)
    require(cross != 0, "The sampled crop arc does not determine a circle")
    return start[0] + (a * ey - b * dy) / cross, start[1] + (b * dx - a * ex) / cross


def read_cache(payload, paper_radius_mm, *, outline_tolerance=0.0):
    expected_arc, expected_outline = RECORD_LAYOUTS[paper_radius_mm]
    require(payload[ARC - 16:ARC] == ARC_OWNER, "Unqualified first Detail A arc owner")
    arc, first_end = point_rows(payload, ARC, expected_arc)
    second = first_end + 169
    require(payload[second - 16:second] == SECOND_ARC_OWNER, "Unqualified second Detail A arc owner")
    mirrored, second_end = point_rows(payload, second, expected_arc)
    outline_start = second_end + 181
    require(payload[outline_start - 16:outline_start] == OUTLINE_OWNER, "Unqualified Detail A outline owner")
    outline, end = point_rows(payload, outline_start, expected_outline)
    desc1, desc2 = payload[first_end:second], payload[second_end:outline_start]
    canonical_arc, canonical_mirrored, canonical_outline = crop_geometry(paper_radius_mm)
    require((arc, mirrored) == (canonical_arc, canonical_mirrored), "The Detail A clipped model arcs differ")
    require(all(dist(a, b) <= outline_tolerance for a, b in zip(outline, canonical_outline, strict=True)),
            "The Detail A crop outline differs")
    for desc, points in ((desc1, arc), (desc2, mirrored)):
        require(desc.startswith(DESCRIPTOR), "Unqualified Detail A arc descriptor")
        start, finish = unpack_from("<3d", desc, 33), unpack_from("<3d", desc, 57)
        require(start == tuple(value * DETAIL_SCALE for value in points[0]) and
                finish == tuple(value * DETAIL_SCALE for value in points[-1]),
                "The Detail A arc descriptor endpoints differ")
        center = unpack_from("<2d", desc, 9)
        require(dist(center, tuple(value * DETAIL_SCALE for value in arc_center(points))) <= 1e-15,
                "The Detail A fitted arc centre differs")
    return ViewCache(arc, mirrored, outline, desc1, desc2, end)


def descriptor(old, points):
    result = bytearray(old)
    pack_into("<2d", result, 9, *(value * DETAIL_SCALE for value in arc_center(points)))
    pack_into("<3d", result, 33, *(value * DETAIL_SCALE for value in points[0]))
    pack_into("<3d", result, 57, *(value * DETAIL_SCALE for value in points[-1]))
    return bytes(result)


def rewrite_cache(payload, paper_radius_mm):
    """Reverse the qualified R15 saved view cache without a target witness."""
    require(paper_radius_mm == 16 and sha256(payload).hexdigest() in SOURCE_CACHES,
            "Unqualified reverse Detail A source cache or radius")
    old = read_cache(payload, 15)
    arc, mirrored, outline = crop_geometry(paper_radius_mm)
    region = (write_rows(arc) + descriptor(old.first_descriptor, arc) +
              write_rows(mirrored) + descriptor(old.second_descriptor, mirrored) + write_rows(outline))
    output = payload[:ARC] + region + payload[old.end:]
    new = read_cache(output, paper_radius_mm)
    require(new.end - old.end == 768 and output[new.end:] == payload[old.end:],
            "Rebuilding Detail A changed a neighboring cache")
    return output
