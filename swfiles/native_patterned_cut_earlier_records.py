# SPDX-License-Identifier: LGPL-2.1-or-later
"""Rewrite the measured 2022 and 2023 Sketch2 radius outside the solid and display."""

from dataclasses import dataclass
from math import cos, isfinite, radians, sin
from struct import pack_into, unpack_from

from .native_counterbore_pmi import caption_offset
from .native_patterned_cut_count_records import Count, INTEGER, PATTERN, index_slot
from .native_patterned_cut_fillet_records import boss_placement, near, need, owner
from .native_patterned_cut_layout import Layout
from .native_patterned_cut_pitch_records import COPY, COPIES, SEED, imperial_text as pitch_text, index_slot as pitch_index
from .native_patterned_cut_radius_records import (
    KEYWORD, KEYWORDS, PMI, RF, TIMELINE, imperial_text, pmi_offset,
)
from .sldtree.archive import read_classes, read_names, read_scalars
from .sldtree.legacy_markers import read_legacy_sketches


# Distances between typed feature-name anchors in the measured lower-width records.
_SKETCH_SPANS = {16000: 2897, 15000: 2893}
_PATTERN_SPANS = {16000: 10646, 15000: 10642}
_PATTERN_SUPPORT = {27: 356, 98: 427}
_ANGLE = radians(17)
_PITCH_RETURN_SUPPORT = b"\xff\xff\x01\0\x13\0moFilletSurfIdRep_c"


@dataclass(frozen=True)
class Dimensions:
    value: float
    scalar: int
    pmi: int
    keywords: tuple[int, int]
    alias_shift: int
    layout: Layout
    pitch_offset: int
    pattern: Count

    @property
    def count(self):
        return self.pattern.count


def _scalar(rows, name_by_offset, label, identity, begin, end):
    candidates = [item for item in rows if begin < item.name_offset < end and name_by_offset[item.name_offset] == label]
    need(len(candidates) == 1 and candidates[0].object_id == identity,
         f"Missing or ambiguous Sketch/feature scalar {label} ID {identity}")
    return candidates[0]


def _count(history, names, streams, pattern, mirror, release):
    added = mirror - pattern - _PATTERN_SPANS[release]
    support = _PATTERN_SUPPORT.get(added)
    need(history.startswith(PATTERN, pattern - 18)
         and (added == 0 or (support is not None and history.startswith(_PITCH_RETURN_SUPPORT, pattern + support))),
         "Unmeasured earlier LPattern1 owner layout")
    d1 = [item.offset + 32 for item in names if pattern < item.offset < mirror and item.value == "D1"]
    d2 = [item.offset + 32 for item in names if pattern < item.offset < mirror and item.value == "D2"]
    need(len(d1) == len(d2) == 1 and d1[0] - pattern == 1580 + added and d2[0] - d1[0] == 3228,
         "Unmeasured earlier LPattern1 count record spacing")
    at = d1[0]
    count, flag, reserved, owner_id = unpack_from("<IBHI", history, at)
    display = at + 373, at + 397
    need(history.startswith(INTEGER, at - 58) and count in (2, 3, 4) and (flag, reserved, owner_id) == (0, 0, 41)
         and unpack_from("<IBHI", history, d2[0]) == (1, 0, 0, 43)
         and all(unpack_from("<d", history, pos)[0] == count for pos in display),
         "Expected a measured one-direction pattern with matching count records")
    pmi = streams[PMI]
    field = caption_offset(pmi, b"D1@LPattern1", b"<DIM>", b"", dimension_type=1)
    need(unpack_from(">d", pmi, field)[0] == count, "The earlier native PMI count disagrees")
    index_slot(streams[KEYWORDS], count)
    return Count(count, at, display, field)


def inspect(streams, release):
    need(release in _SKETCH_SPANS and {RF, PMI, KEYWORDS} <= streams.keys(),
         "Expected the measured earlier native radius streams")
    history = streams[RF]
    names = read_names(history)
    boundaries = [owner(names, identity, name) for identity, name in TIMELINE]
    need(boundaries == sorted(boundaries), "The original native feature order changed")
    _, boss, sketch, cut, pattern, mirror, fillet = boundaries
    label_by_offset = {item.offset: item.value for item in names}
    scalars = read_scalars(history, names, sw_version=release)
    driver = _scalar(scalars, label_by_offset, "D1", 51, sketch, cut)
    at, value = driver.offset, driver.value
    shift = 694 - (at - sketch)
    need(driver.radial_driving is True and shift in (0, 15)
         and cut - sketch == _SKETCH_SPANS[release] - 2 * shift,
         "Unmeasured earlier driving Sketch2 radius or circle ownership")
    need(all(history[sketch + offset - 2:sketch + offset] == b"\x1e\x00" for offset in (259, 401)),
         "Unexpected earlier center or rim point framing")
    x, y = unpack_from("<2d", history, sketch + 259)
    need(all(map(isfinite, (x, y, value))) and value > 0, "Malformed Sketch2 circle")
    for offset in (942 - shift, 990 - shift):
        need(all(near(a, b) for a, b in zip(unpack_from("<2d", history, at + offset), (x, y), strict=True)),
             "Earlier radial display snapshots disagree with the Sketch2 center")
    need(all(near(unpack_from("<d", history, at + delta)[0], value) for delta in (0, 926 - shift, 1184 - shift)),
         "The earlier native radius copies disagree with the driving scalar")
    px, py = unpack_from("<2d", history, at - 293 + shift)
    need(near(px, x + value * cos(_ANGLE)) and near(py, y + value * sin(_ANGLE)),
         "The earlier Sketch2 rim point disagrees with its driving dimension")
    sketches = [entry for entry in read_legacy_sketches(history, names, []) if entry.owner_offset == sketch]
    need(len(sketches) == 1 and len(sketches[0].segments) == 1, "Missing the earlier native circle's actual geometry")
    circle, = sketches[0].segments
    need(circle["kind"] == "arc" and circle["full_circle"] and not circle["construction"]
         and near(circle["radius"] / 1000, value)
         and all(near(a / 1000, b) for a, b in zip(circle["center"], (x, y, 0.), strict=True)),
         "The actual preceding circle geometry differs from the earlier driving scalar")

    pmi = pmi_offset(streams[PMI])
    need(near(unpack_from(">d", streams[PMI], pmi)[0], value), "The earlier native Sketch2 PMI radius disagrees")
    hits = tuple(KEYWORD.finditer(streams[KEYWORDS]))
    need(len(hits) == 1 and streams[KEYWORDS].count(b'Name="Sketch2"') == 1 and hits[0][2] == imperial_text(value),
         "The earlier Sketch2 keyword radius disagrees")
    count = _count(history, names, streams, pattern, mirror, release)
    pitch = _scalar(scalars, label_by_offset, "D3", 42, pattern, mirror)
    need(pitch.offset - count.rf == 1496, "Unmeasured earlier driving pitch owner")
    axial = _scalar(scalars, label_by_offset, "D1", 27, boss, sketch)
    outer, depth = boss_placement(history, names, read_classes(history), None, axial.value)
    top = _scalar(scalars, label_by_offset, "D1", 49, fillet, len(history))
    layout = Layout(outer, depth, x, y, pitch.value, top.value)
    layout.check_radius(value, instances=count.count)
    return Dimensions(value, at, pmi, hits[0].span(2), shift, layout, pitch.offset, count)


def radius_replacements(streams, source, after_m):
    """Return the changed expanded RF, PMI and Keyword streams."""
    rf, pmi = bytearray(streams[RF]), bytearray(streams[PMI])
    shift = source.alias_shift
    rim_x = source.layout.x + after_m * cos(_ANGLE)
    rim_y = source.layout.y + after_m * sin(_ANGLE)
    pack_into("<2d", rf, source.scalar - 293 + shift, rim_x, rim_y)
    for delta in (0, 926 - shift, 1184 - shift):
        pack_into("<d", rf, source.scalar + delta, after_m)
    pack_into(">d", pmi, source.pmi, after_m)
    start, end = source.keywords
    keywords = streams[KEYWORDS]
    changed = {RF: bytes(rf), PMI: bytes(pmi), KEYWORDS: keywords[:start] + imperial_text(after_m) + keywords[end:]}
    return {name: data for name, data in changed.items() if data != streams[name]}


def pitch_replacements(streams, source, target):
    original = source.layout
    history = streams[RF]
    at = source.pitch_offset
    kind, state = unpack_from("<HI", history, at-40)
    alias = history[at-34:at-22]
    qualified = ((kind == 0x8109 and state in (1, 2) and alias == bytes.fromhex("0b810480fffeff0244003300")) or
                 (source.alias_shift == 15 and kind == 0x8116 and state == 2
                  and alias == bytes.fromhex("da800480fffeff0244003300")))
    need(qualified
         and all(near(unpack_from("<d", history, at + relative)[0], original.pitch) for relative in COPIES),
         "The stored pattern drive and its typed copies disagree")
    seed = unpack_from("<3d", history, at + SEED)
    copy = unpack_from("<3d", history, at + COPY)
    need(all(near(a, b) for a, b in zip(seed, (original.x, original.y, 0.), strict=True))
         and all(near(a, b) for a, b in zip(copy, (original.x + original.pitch, original.y, 0.), strict=True)),
         "The pattern translation does not match the original bore owners")
    annotations = streams[PMI]
    dimension = caption_offset(annotations, b"D3@LPattern1", b"<DIM>", dimension_type=1)
    need(near(unpack_from(">d", annotations, dimension)[0], original.pitch), "The native pitch annotation disagrees")
    keywords = streams[KEYWORDS]
    start, end = pitch_index(keywords, original.pitch, source.count)
    rf, pmi = bytearray(history), bytearray(annotations)
    for relative in COPIES:
        pack_into("<d", rf, at + relative, target.pitch)
    pack_into("<d", rf, at + COPY, target.x + target.pitch)
    pack_into(">d", pmi, dimension, target.pitch)
    updates = {RF: bytes(rf), PMI: bytes(pmi), KEYWORDS: keywords[:start] + pitch_text(target.pitch) + keywords[end:]}
    return {name: data for name, data in updates.items() if data != streams[name]}
