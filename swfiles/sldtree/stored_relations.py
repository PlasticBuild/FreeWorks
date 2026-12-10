# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read the sketch relations SOLIDWORKS stores with each sketch (SOLIDWORKS 2025 files).

A relation record is ``-1``, 16 or 17 zero bytes, the ``swConstraintType_e`` number, an entity
count, ``u16 0``, ``u32 0xfffe`` and then one entry per entity:

- ``u16 0``: no entity (a horizontal or vertical relation on one line has a null second entry),
- ``u16 tag, u16 handle, i32 -1, i32 0``: a handle of the class ``tag & 0x7fff``,
- a ``u16`` below ``0x8000``: a back reference to an object outside the sketch (left out).

A handle is the 0-based position of a record of its own kind in the sketch's record list: points
in point order, lines and arcs each in curve order (records that are not drawn count too). The
class tags are per file. Point records list the line and arc handles that end on them, which tells
the line and arc tags apart; the point tag is the remaining one.

Each relation becomes ``{"sw_type": n, "entities": [...]}`` with entities in the rebuild form: a
segment index for a line or arc, ``[segment, "start" | "end" | "center"]`` for a point. A relation
is left out when any of its entities is not in the sketch's segments.
"""
from __future__ import annotations

import math
import re
import struct
from collections import Counter, defaultdict

from . import legacy_markers as lm

_HEADER = re.compile(rb"\xff\xff\xff\xff\x00{16,17}([\x00-\x3f])\x00\x00\x00([\x01-\x08])\x00\x00\x00"
                     rb"\x00\x00\xfe\xff\x00\x00", re.S)
# swConstraintType_e numbers the rebuild turns into sketch constraints (fixed is left out on purpose)
_TYPES = {4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 25, 26, 27, 28, 42}
_TOL = 1e-6


def _u16(data, at):
    return struct.unpack_from("<H", data, at)[0] if at + 2 <= len(data) else None


def _entities(payload, at, count):
    """The entries after a relation head: (tag, handle) | None for a null entry | False if unknown."""
    out = []
    for _ in range(count):
        tag = _u16(payload, at)
        if tag is None:
            return None
        if tag == 0:
            out.append(None)
            at += 2
        elif tag & 0x8000 and tag != 0xFFFF and at + 12 <= len(payload):
            tag, handle, minus, zero = struct.unpack_from("<HHii", payload, at)
            if (minus, zero) != (-1, 0):
                return None
            out.append((tag, handle))
            at += 12
        else:
            out.append(False)
            at += 2
    return out


def _refs(payload, fields):
    """(tag, handle) entries a point record lists after its coordinates."""
    at = fields + 18
    count = _u16(payload, at + 2)
    out = []
    if count is None or count > 16:
        return out
    at += 4
    for _ in range(count):
        tag = _u16(payload, at)
        if tag is None:
            break
        if tag == 0xFFFF:                                  # class declaration, then its object
            length = _u16(payload, at + 4) or 0
            at += 6 + length + 10
        elif tag & 0x8000 and at + 12 <= len(payload) and struct.unpack_from("<ii", payload, at + 4) == (-1, 0):
            out.append((tag, _u16(payload, at + 2)))
            at += 12
        else:
            at += 2
    return out


def _sketch_records(payload, start, end):
    """Points, lines and arcs (record offsets, in record order) of the one record list in a region."""
    lists = [item for item in lm._record_lists(payload) if start <= item.first < end]
    if len(lists) != 1:
        return None
    record_list = lists[0]
    roster = [lm._point_coordinates(payload, offset) for offset in record_list.points]
    kinds = []
    for offset in record_list.curves:
        fields = lm._curve_fields(payload, offset)
        if fields is None:
            kinds.append(None)              # an external entity (a converted edge)
            continue
        if fields + 20 > len(payload):
            return None
        sense = struct.unpack_from("<i", payload, fields + 16)[0]
        if sense in (-1, 1):
            kinds.append("arc")
        elif not sense & 0xFFFF:
            kinds.append("line")
        else:
            return None
    # Lines and arcs each number their records 1, 2, ... (the u32 before a record). An external
    # entity is of the kind whose numbering it fills: a gap first, else the next number.
    number = [struct.unpack_from("<i", payload, offset - 4)[0] for offset in record_list.curves]
    used = {kind: {n for n, k in zip(number, kinds) if k == kind} for kind in ("line", "arc")}
    for position, kind in enumerate(kinds):
        if kind is not None:
            continue
        n = number[position]
        gap = [k for k in ("line", "arc") if n not in used[k] and used[k] and n < max(used[k])]
        nxt = [k for k in ("line", "arc") if n == max(used[k], default=0) + 1]
        choice = gap if gap else nxt
        if len(choice) != 1:
            return None
        kinds[position] = choice[0]
        used[choice[0]].add(n)
    lines = [offset for offset, kind in zip(record_list.curves, kinds) if kind == "line"]
    arcs = [offset for offset, kind in zip(record_list.curves, kinds) if kind == "arc"]
    return record_list, roster, lines, arcs


def _same(a, b):
    return a is not None and b is not None and math.dist(a[:2], b[:2]) <= _TOL * max(1.0, abs(a[0]), abs(a[1]))


def _segment_of(segment, segments):
    if segment is None:
        return None
    hits = []
    for index, other in enumerate(segments):
        if other.get("kind") != segment["kind"]:
            continue
        if segment["kind"] == "line":
            if ((_same(segment["start"], other["start"]) and _same(segment["end"], other["end"]))
                    or (_same(segment["start"], other["end"]) and _same(segment["end"], other["start"]))):
                hits.append(other.get("index", index))
        elif _same(segment.get("center"), other.get("center")) and abs(segment["radius"] - other["radius"]) <= _TOL * max(1.0, segment["radius"]):
            ends = (segment["start"], segment["end"])
            if segment.get("full_circle") and other.get("full_circle"):
                hits.append(other.get("index", index))
            elif any(_same(e, other["start"]) for e in ends) and any(_same(e, other["end"]) for e in ends):
                hits.append(other.get("index", index))
    return hits[0] if len(hits) == 1 else None


def _point_of(at, segments):
    if at is None:
        return None
    for role in ("start", "end", "center"):
        hits = [seg.get("index", index) for index, seg in enumerate(segments)
                if seg.get(role) is not None and not (role != "center" and seg.get("full_circle"))
                and _same(at, seg[role])]
        if hits:
            return [hits[0], role]
    return None


def _regions(tree, names, payload):
    features = {item.get("name"): item for item in tree.get("features", [])}
    owners = sorted((name.offset, name.value) for name in names if name.value in features)
    for position, (offset, value) in enumerate(owners):
        item = features[value]
        sketch = item.get("sketch") if item.get("type") == "ProfileFeature" else None
        if not isinstance(sketch, dict) or not sketch.get("segments") or sketch.get("relations"):
            continue
        end = owners[position + 1][0] if position + 1 < len(owners) else len(payload)
        yield sketch, offset, end


def annotate(tree: dict, payload: bytes | None, names) -> int:
    """Fill ``sketch["relations"]`` of the sketches that have none from the stored records."""
    if not payload:
        return 0
    found = []
    votes: dict[int, Counter] = defaultdict(Counter)
    for sketch, start, end in _regions(tree, names, payload):
        records = _sketch_records(payload, start, end)
        if records is None:
            continue
        record_list, roster, lines, arcs = records
        ends = []                           # (point position, tag, line ends?, arc ends?)
        for position, offset in enumerate(record_list.points):
            fields = lm._record_fields(payload, offset)
            if fields is None:
                continue
            for tag, handle in _refs(payload, fields):
                on_line = on_arc = None
                if handle < len(lines) and lm._curve_fields(payload, lines[handle]) is not None:
                    f = lm._curve_fields(payload, lines[handle])
                    on_line = position in struct.unpack_from("<HH", payload, f)
                if handle < len(arcs) and lm._curve_fields(payload, arcs[handle]) is not None:
                    f = lm._curve_fields(payload, arcs[handle])
                    on_arc = position in struct.unpack_from("<HH", payload, f) + (_u16(payload, f + 20),)
                votes[tag]["line"] += bool(on_line)
                votes[tag]["arc"] += bool(on_arc)
                ends.append((tag, on_line, on_arc))
        rows = []
        for match in _HEADER.finditer(payload, start, end):
            kind, count = match.group(1)[0], match.group(2)[0]
            entities = _entities(payload, match.end(), count)
            if kind in _TYPES and entities and False not in entities:
                rows.append((kind, entities))
        if rows:
            found.append((sketch, records, rows, ends))
    tags = {tag: counts.most_common(1)[0][0] for tag, counts in votes.items()
            if len(counts) == 1 or counts.most_common(2)[0][1] > counts.most_common(2)[1][1]}
    if "arc" not in tags.values():
        # An arc tag that no point record lists (its class is declared there instead): the tag
        # that concentric, coradial or tangent relations use beside the line tag.
        arcish = Counter(entry[0] for _, _, rows, _ in found for kind, entities in rows if kind in (6, 10, 14, 28)
                         for entry in entities if entry and entry[0] not in tags)
        pointish = {entities[0][0] for _, _, rows, _ in found for kind, entities in rows if kind == 12 and entities[0]}
        arcish = [tag for tag in arcish if tag not in pointish]
        if len(arcish) == 1:
            tags[arcish[0]] = "arc"
    if len(set(tags.values())) != len(tags):
        return 0                                         # two tags for one kind: not understood
    filled = 0
    for sketch, (record_list, roster, lines, arcs), rows, ends in found:
        if any(on_line is False if tags.get(tag) == "line" else on_arc is False if tags.get(tag) == "arc" else False
               for tag, on_line, on_arc in ends):
            continue                        # a point lists a curve handle that does not end on it
        segments = sketch["segments"]
        used = {tag for _, entities in rows for entry in entities if entry for tag in (entry[0],)}
        point_tags = used - set(tags)
        if len(point_tags) > 1:
            continue
        out = []
        for kind, entities in rows:
            converted = []
            for entry in entities:
                if entry is None:
                    continue
                tag, handle = entry
                role = tags.get(tag, "point")
                if role == "point":
                    at = roster[handle] if handle < len(roster) else None
                    converted.append(_point_of(at, segments))
                else:
                    pool = lines if role == "line" else arcs
                    segment = lm._emit_curve(payload, pool[handle], roster)[0] if handle < len(pool) else None
                    converted.append(_segment_of(segment, segments))
            if converted and None not in converted:
                out.append({"sw_type": kind, "entities": converted})
        if out:
            sketch["relations"] = out
            filled += 1
    return filled


__all__ = ["annotate"]
