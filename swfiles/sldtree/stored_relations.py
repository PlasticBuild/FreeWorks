# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read the sketch relations SOLIDWORKS stores with each sketch.

A relation record is ``-1``, 16 or 17 zero bytes, the ``swConstraintType_e`` number, ``u16 2`` (a
driving one), ``u16 0`` (1 = no longer used), ``u16 0``, ``u32 0xfffe`` and then one entry per entity,
three for a symmetric relation (two entities and the axis) and an intersection (two curves and the
point), two for the others:

- ``u16 0``: no entity (a horizontal or vertical relation on one line has a null second entry),
- ``u16 tag, u16 handle, i32 -1, i32 0``: a handle of the class ``tag & 0x7fff``,
- a ``u16`` below ``0x8000``: a back reference to an object outside the sketch (left out).

A handle is the 0-based position of a record of its own kind in the sketch's record list: points
in point order, lines and arcs each in curve order (records that are not drawn count too). The
class tags are per file. Point records list the line and arc handles that end on them, which tells
the line and arc tags apart; the point tag is the remaining one.

Each relation becomes ``{"sw_type": n, "entities": [...]}`` with entities in the rebuild form: a
segment index for a line or arc, ``[segment, "start" | "end" | "center"]`` for a point, "origin" for
the part's origin (``origin_points``). A relation is left out when any of its entities is not in the
sketch's segments.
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
_THREE = {11, 13}                                         # kinds with three entities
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


def _owners(payload, records, segments):
    """{position of a point record: [[segment, role], ...]}: the lines and arcs that say they end on, or turn about, it.

    Several point records may lie on one place (a slot's end arc and a hole in it), so the place alone doesn't tell
    whose point a relation means."""
    _record_list, roster, lines, arcs = records
    owners = defaultdict(list)
    for kind, pool in (("line", lines), ("arc", arcs)):
        for offset in pool:
            fields = lm._curve_fields(payload, offset)
            if fields is None or fields + 22 > len(payload):
                continue
            index = _segment_of(lm._emit_curve(payload, offset, roster)[0], segments)
            segment = next((s for i, s in enumerate(segments) if s.get("index", i) == index), None)
            if segment is None:
                continue
            for position in dict.fromkeys(struct.unpack_from("<HH", payload, fields)):
                at = roster[position] if position < len(roster) else None
                role = next((r for r in ("start", "end") if not segment.get("full_circle") and _same(at, segment.get(r))), None)
                if role is not None:
                    owners[position].append([index, role])
            centre = _u16(payload, fields + 20) if kind == "arc" else None
            if centre is not None and centre < len(roster) and _same(roster[centre], segment.get("center")):
                owners[centre].append([index, "center"])
    return owners


def _places(payload, points, rows, tags, roster, owners, zero, segments):
    """A function that gives the entity a point record stands for: "origin", [segment, role] or None.

    The middle of a centre rectangle is a point of its own, on no line or arc. A sketch here has no such points, so
    the relations that hold the rectangle round the origin were left out. A point like that stands for the point of a
    line or arc, or the origin, that a relation puts it on."""
    def own(handle):
        return ("origin" if handle in zero else owners[handle][0] if owners.get(handle)
                else _point_of(roster[handle] if handle < len(roster) else None, segments))

    together = []                                          # sets of point records that are one point
    for kind, entities in rows:
        handles = {entry[1] for entry in entities if entry and entry[0] not in tags}
        if kind in (9, 42) and len(entities) == 2 and len(handles) == 2 and all(entities) and not any(
                entry[0] in tags for entry in entities):
            rest = [group for group in together if not group & handles]
            together = rest + [handles.union(*(group for group in together if group & handles))]

    def place(handle):
        found = own(handle)
        if found is None and handle < len(points) and not lm._external_record(payload, points[handle]):
            group = next((group for group in together if handle in group), ())
            named = [entity for entity in map(own, sorted(group)) if entity is not None]
            found = next((entity for entity in named if entity != "origin"), "origin" if named else None)
        return found
    return place


def _shared_centres(owners):
    """A line end and the centre of an arc that are one point record (the middle line of a slot): coincident."""
    out = []
    for rows in owners.values():
        centres = [row for row in rows if row[1] == "center"]
        others = [row for row in rows if row[1] != "center"] or centres[:1]
        out.extend({"sw_type": 9, "entities": [others[0], centre]} for centre in centres if centre != others[0])
    return out


def origin_points(payload, sketch, points, origin):
    """Positions of the point records that stand for the part's origin, when it lies on the sketch's own origin.

    Such a record names the object it was taken from behind its sixteen ``ff`` bytes: zeros, in newer files one more
    word, the object's number, its stamp, then the handle of the object's point. ``origin`` is the number of the
    Origin feature."""
    model = sketch.get("to_model") or {}
    turn, base = model.get("rotation") or (), model.get("origin") or ()
    if not origin or len(turn) != 9 or len(base) != 3 or any(
            abs(sum(a * b for a, b in zip(turn[i:i + 3], base))) > _TOL for i in (0, 3)):
        return set()
    out = set()
    for position, offset in enumerate(points):
        if not lm._external_record(payload, offset):
            continue
        end = points[position + 1] if position + 1 < len(points) else offset + 400
        at = payload.find(b"\xff" * 16, offset + 35, end) + 16
        for gap in (8, 20, 24) if at >= 16 and at + 44 <= len(payload) else ():
            number, stamp, tag, handle, minus, zero = struct.unpack_from("<IIHHii", payload, at + gap)
            if (number == origin and stamp and tag & 0x8000 and tag != 0xFFFF and (handle, minus, zero) == (0, -1, 0)
                    and not any(payload[at:at + min(gap, 20)])):
                out.add(position)
                break
    return out


def origin_number(raw, names):
    """The object number of the part's Origin feature, None when it isn't clear."""
    called = {row.get("name") for row in raw or () if row.get("kind") == "Origin"}
    found = {name.object_id for name in names if name.object_id and name.value in called}
    return found.pop() if len(found) == 1 else None


def _regions(tree, names, payload, again=False):
    features = {item.get("name"): item for item in tree.get("features", [])}
    owners = sorted((name.offset, name.value) for name in names if name.value in features)
    for position, (offset, value) in enumerate(owners):
        item = features[value]
        sketch = item.get("sketch") if item.get("type") == "ProfileFeature" else None
        if not isinstance(sketch, dict) or not sketch.get("segments") or (sketch.get("relations") and not again):
            continue
        end = owners[position + 1][0] if position + 1 < len(owners) else len(payload)
        yield sketch, offset, end


def _curve_tags(votes):
    """{class tag: "line" | "arc"} from how often a point record's handle of that tag ends on the point."""
    return {tag: counts.most_common(1)[0][0] for tag, counts in votes.items()
            if len(counts) == 1 or counts.most_common(2)[0][1] > counts.most_common(2)[1][1]}


def _count_votes(payload, records, votes):
    """Add the curve handles of the point records to ``votes``; returns (tag, ends on line?, ends on arc?) of each."""
    record_list, _roster, lines, arcs = records
    ends = []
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
    return ends


def annotate(tree: dict, payload: bytes | None, names, origin=None, again=False, skip=None) -> int:
    """Fill ``sketch["relations"]`` of the sketches that have none from the stored records.

    ``again``: also the sketches that have some, when all of those are among the ones read now. ``skip``: a test
    for sketches to leave alone."""
    if not payload:
        return 0
    found = []
    votes: dict[int, Counter] = defaultdict(Counter)
    for sketch, start, end in _regions(tree, names, payload, again):
        if skip is not None and skip(sketch):
            continue
        records = _sketch_records(payload, start, end)
        if records is None:
            continue
        ends = _count_votes(payload, records, votes)
        rows = []
        for match in _HEADER.finditer(payload, start, end):
            kind = match.group(1)[0]
            entities = _entities(payload, match.end(), 3 if kind in _THREE else match.group(2)[0])
            if kind in _TYPES and entities and False not in entities:
                rows.append((kind, entities))
        if rows:
            found.append((sketch, records, rows, ends))
    tags = _curve_tags(votes)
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
        zero = origin_points(payload, sketch, record_list.points, origin)
        owners = _owners(payload, (record_list, roster, lines, arcs), segments)
        place = _places(payload, record_list.points, rows, tags, roster, owners, zero, segments)
        out = []
        for kind, entities in rows:
            converted = []
            for entry in entities:
                if entry is None:
                    continue
                tag, handle = entry
                role = tags.get(tag, "point")
                if role == "point":
                    converted.append(place(handle))
                else:
                    pool = lines if role == "line" else arcs
                    segment = lm._emit_curve(payload, pool[handle], roster)[0] if handle < len(pool) else None
                    converted.append(_segment_of(segment, segments))
            if len(converted) == 2 and converted[0] == converted[1]:
                continue                    # the other one is a corner of the part, which has no entity here
            if kind == 9 and any(isinstance(a, list) and a[0] == b for a in converted for b in converted):
                continue                    # a line and its own end
            if converted and None not in converted:
                out.append({"sw_type": kind, "entities": converted})
        out.extend(row for row in _shared_centres(owners) if out and row not in out)
        if out and all(old in out for old in sketch.get("relations") or ()):
            sketch["relations"] = out
            filled += 1
    return filled


__all__ = ["annotate", "origin_number", "origin_points"]
