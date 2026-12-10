# SPDX-License-Identifier: LGPL-2.1-or-later
"""Derive a single Detail view's late plane and sketch owners from fresh Front owners."""

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from runpy import run_path
from struct import pack, pack_into, unpack_from


HERE = Path(__file__).resolve().parent
PARENT = run_path(str(HERE / "detail_parent_crop.py"))
SUFFIX = run_path(str(HERE / "detail_suffix.py"))
NODES, HISTORY = PARENT["NODES"], PARENT["HISTORY"]
TAG, WIDE, require, only = PARENT["TAG"], PARENT["WIDE"], PARENT["require"], PARENT["only"]
CHANGE = SUFFIX["change"]
CHILD_START = 4598
CHILD_END = 6846
TRANSFORM_START = 6966
FRONT_DRAWING_PLANE_ALIAS = 0x80E2
CHILD_MODEL_REFERENCE = 0x144
CLOCK_TICK_DELTAS = (1158832, 2196658)
# The Plane2 digest uses the known alias in place of its first-use class declaration.
FRONT_OWNER_DIGESTS = (
    "fa7ca606c527d3707f83d6a7e6ddbf8b9f71a214a044f6e64fe7e83fadd9688e",
    "1f14a237c123f1e54e22a375283bfbfba6167fdb4a3ef6096d86603a663682d7",
    "8aa57609192b4b36c27485be56bd05ed3498e07ad8614c41f41acd58869a6897",
)


@dataclass(frozen=True)
class LatePlanesDraft:
    result: bytes
    source_spans: tuple[tuple[int, int], ...]
    child_spans: tuple[tuple[str, int, int], ...]


@dataclass(frozen=True)
class PreTransformDraft:
    result: bytes
    source_span: tuple[int, int]


def clock_after(creation_stamp, fraction_ticks, delta):
    PARENT["owner_clock"](creation_stamp, fraction_ticks)
    carry, fraction = divmod(fraction_ticks + delta, PARENT["TICKS_PER_SECOND"])
    return PARENT["owner_clock"](creation_stamp + carry, fraction)


def read_front_templates(definition, front_body_at, history_delta):
    owners = NODES["read_front_owners"](definition, front_body_at)
    plane3 = only(definition, WIDE("Plane3"), owners.sketch_body, owners.relation_manager)
    sketch3 = only(definition, WIDE("Sketch3"), plane3, owners.relation_manager)
    bounds = (owners.plane_body - 4, owners.sketch_body - 4, plane3 - 4, sketch3 - 4)
    spans = tuple(zip(bounds[:-1], bounds[1:], strict=True))
    templates = [definition[left:right] for left, right in spans]
    require(tuple(map(len, templates)) == (505, 661, 446), "Unexpected Front owner boundaries")
    tag = TAG("moDrawingRefPlnData_c")
    start = only(templates[0], tag)
    require(start == 299 and len(tag) == 27, "Unexpected Front plane-data declaration position")
    templates[0] = templates[0][:start] + pack("<H", FRONT_DRAWING_PLANE_ALIAS + history_delta) + templates[0][start + len(tag):]
    require(tuple(sha256(owner).hexdigest() for owner in templates) == FRONT_OWNER_DIGESTS,
            "Unqualified Front plane and sketch templates")
    return owners, templates, spans


def identity(template, original, new, previous_flag, new_flag, alias, feature_alias, shift, clock):
    row = bytearray(template)
    old_name, old_id = original
    new_name, new_id = new
    require(len(old_name) == len(new_name) and row[4:].startswith(WIDE(old_name)), "Unexpected template owner name")
    row[4:4 + len(WIDE(old_name))] = WIDE(new_name)
    flag_at = 4 + len(WIDE(new_name)) + 7
    CHANGE(row, flag_at, "B", previous_flag, new_flag)
    CHANGE(row, flag_at + 1, "I", old_id, new_id)
    CHANGE(row, 0, "H", alias, alias + shift)
    CHANGE(row, 2, "H", feature_alias, feature_alias + shift)
    pack_into("<2I", row, flag_at + 118, *clock)
    return row


def pose(row, offset, source, new):
    old = unpack_from("<" + "d" * len(source), row, offset)
    require(old == source, "Unexpected inherited late owner coordinates")
    pack_into("<" + "d" * len(new), row, offset, *new)


def author_late_planes(definition, front_body_at, *, creation_stamp, fraction_ticks=0, resaved=False):
    """Return Plane4, Sketch4, Plane5, and Sketch5 as a spliceable generated block."""
    require(type(resaved) is bool, "Expected a measured save-state variant")
    shift = len(HISTORY["creation_records"](creation_stamp)[1])
    owners, (plane2, blank_sketch, plane3), source_spans = read_front_templates(definition, front_body_at, shift)
    nodes = NODES["emit_nodes"](owners, creation_stamp)
    x, y, z, scale = unpack_from("<4d", nodes["child-view-transform.bin"])
    front_x, front_y = NODES["FRONT_CENTER"]
    front_scale = 2.0
    front_offset = (-front_x / front_scale, -front_y / front_scale)
    child_offset = (-x / scale, -y / scale)
    prior_inverse, child_inverse = 1 / front_scale, 1 / scale
    first_clock, second_clock = (clock_after(creation_stamp, fraction_ticks, delta) for delta in CLOCK_TICK_DELTAS)
    flag = 0xC0 if resaved else 0x40
    feature = owners.feature_alias
    first_plane = identity(plane2, ("Plane2", 12), ("Plane4", 20), 0xC0, flag, owners.plane_alias, feature, shift, first_clock)
    pose(first_plane, 301, (front_x, front_y), (x, y))
    pose(first_plane, 350, (*front_offset, 0.0), (*child_offset, 0.0))
    CHANGE(first_plane, 374, "d", prior_inverse, child_inverse)

    second_plane = identity(plane3, ("Plane3", 14), ("Plane5", 22), 0xC0, flag, owners.plane_alias, feature, shift, second_clock)
    CHANGE(second_plane, 299, "H", 0x8079, 0x8079 + shift)

    def child_sketch(name, number, clock, relation, transform, inverse, saved_state):
        row = identity(blank_sketch, ("Sketch2", 13), (name, number), 0xC0, flag, owners.sketch_alias,
                       feature, shift, clock)
        for offset, value in ((179, 0x807E), (496, 0x8082), (498, 0x805D)):
            CHANGE(row, offset, "H", value, value + shift)
        CHANGE(row, 591, "I", 0xE0, CHILD_MODEL_REFERENCE + relation)
        pose(row, 598, (*front_offset, 0.0), transform)
        CHANGE(row, 622, "d", prior_inverse, inverse)
        CHANGE(row, 645, "I", 0x67, saved_state)
        return row

    sketch4 = child_sketch("Sketch4", 21, first_clock, 4, (*child_offset, 0.0), child_inverse, 0x69 if resaved else 0x68)
    sketch5 = child_sketch("Sketch5", 23, second_clock, 14, (0.0, 0.0, z / scale), 1.0, 0x65)
    rows = (("Plane4", first_plane), ("Sketch4", sketch4), ("Plane5", second_plane), ("Sketch5", sketch5))
    at = CHILD_START
    child_spans = []
    for name, row in rows:
        child_spans.append((name, at, at + len(row)))
        at += len(row)
    require(at == CHILD_END, "Generated child plane and sketch boundary moved")
    return LatePlanesDraft(b"".join(row for _, row in rows), source_spans, tuple(child_spans))


def author_pretransform(definition, front_body_at, *, creation_stamp, fraction_ticks=0):
    """Derive the child's owner tail immediately before its independent transform."""
    HISTORY["creation_records"](creation_stamp)
    _, start, _, before, tail, _ = PARENT["qualified_front"](definition, front_body_at)
    length = TRANSFORM_START - CHILD_END
    result = bytearray(tail[:length])
    require(len(result) == 120 and result[93:97] == b"\xff" * 4 and result[105:] ==
            pack("<HIH7x", 2, 350108, 1), "Unexpected inherited view clock owner")
    pack_into("<2I", result, 97, *clock_after(creation_stamp, fraction_ticks, 1148990))
    source_start = start + len(before)
    return PreTransformDraft(bytes(result), (source_start, source_start + length))
