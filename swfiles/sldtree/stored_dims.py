# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read the sketch dimensions SOLIDWORKS stores with each sketch, with the lines, arcs and points each one measures.

Behind a dimension's name ("D1") stand its value and what it is tied to. Counted from the value (f64, metres or
radians):

- +8 three zero bytes, +11 u32 number, +15 fourteen bytes, then +29 one byte: 1 = a driven (reference) dimension,
- +31 (+32 in newer files) u32 kind (``swConstraintType_e``: 1 distance, 2 angle, 3 radius, 15 diameter), u16
  2 = driving or 3 = driven, u16 state, u32 0,
- one entry per entity (one for a radius or diameter, two for the others): ``u16 tag, u16 handle, i32 -1, i32 0``, numbered as in ``stored_relations``,
- for a distance two u16: where it touches each entity (1 = centre, 2 = near side, 3 = far side of an arc).

State 1 marks a record SOLIDWORKS no longer uses (the size before an edit); only state 0 is read.

Nothing is guessed: a dimension is taken over only when the entities the file names are lines, arcs or points of
the sketch (or the part's origin) and measure exactly the stored value. Each becomes ``{"name", "kind", "a", "b",
"value", "driving"}`` in ``sketch["stored_dimensions"]`` (mm, degrees), with entities in the form of
``stored_relations``.
"""
from __future__ import annotations

import math
import struct
from collections import Counter, defaultdict

from . import legacy_markers as lm
from . import stored_relations as sr

_KINDS = {1: 2, 2: 2, 3: 1, 15: 1}            # kind: entities it needs
_TOL = 1e-6                                   # mm; degrees for an angle
# sketches with constraints of their own, made for one kind of profile
_OWN = ("slot_bores", "center_cut_diameter", "drill_points", "slots", "rectangle_anchor")
_PLAIN = ("native_local_origin", "native_config_sketch", "native_helper_lines", "native_closing_lines",
          "native_outline_split", "native_raw_sketch")


def _special(sketch) -> bool:
    return any(key in _OWN or key.startswith("converted_") or (key.startswith("native_") and key not in _PLAIN)
               for key in sketch)


def _record(payload, name):
    """(value offset, kind, drives?, first entry) of the live dimension record behind a name, or None."""
    text = name.offset + 4 + 2 * len(name.value)
    at = payload.find(b"\xff\xfe\xff\0\0\0", text, text + 40)
    if at < 0:
        return None
    value = at + 6
    for shift in (31, 32):
        if value + shift + 12 > len(payload) or any(payload[value + 8:value + 11]):
            return None
        kind, use, state, zero = struct.unpack_from("<IHHI", payload, value + shift)
        if kind in _KINDS and (use, payload[value + 29]) in ((2, 0), (3, 1)) and state == 0 and zero == 0:
            return value, kind, use == 2, value + shift + 12
    return None


def _entries(payload, at, count):
    out = []
    for _ in range(count):
        if at + 12 > len(payload):
            return None
        tag, handle, minus, zero = struct.unpack_from("<HHii", payload, at)
        if not tag & 0x8000 or tag == 0xFFFF or (minus, zero) != (-1, 0):
            return None
        out.append((tag, handle))
        at += 12
    return out, at


def _off_line(point, line):
    (x0, y0), (x1, y1) = line["start"][:2], line["end"][:2]
    length = math.hypot(x1 - x0, y1 - y0)
    return abs((point[0] - x0) * (y1 - y0) - (point[1] - y0) * (x1 - x0)) / length if length > _TOL else None


def _same(a, b):
    return a is not None and abs(a - b) <= _TOL


def _distance(a, b, value):
    """The constraint kind of a distance between two (role, geometry) entities, None if they don't measure it."""
    if a[0] == b[0] == "line":
        return "Distance" if all(_same(_off_line(b[1][end], a[1]), value) for end in ("start", "end")) else None
    if "line" in (a[0], b[0]):
        line, other = (a, b) if a[0] == "line" else (b, a)
        point = other[1]["center"] if other[0] == "arc" else other[1]
        return "Distance" if _same(_off_line(point, line[1]), value) else None
    p, q = (item[1]["center"] if item[0] == "arc" else item[1] for item in (a, b))
    dx, dy = abs(q[0] - p[0]), abs(q[1] - p[1])
    if _same(dx, value) != _same(dy, value):
        return "DistanceX" if _same(dx, value) else "DistanceY"
    return "Distance" if _same(math.hypot(dx, dy), value) and not _same(dx, value) else None


def _angle(a, b, value):
    u, v = ((g["end"][0] - g["start"][0], g["end"][1] - g["start"][1]) for g in (a, b))
    size = abs(math.degrees(math.atan2(u[0] * v[1] - u[1] * v[0], u[0] * v[0] + u[1] * v[1])))
    return min(abs(size - value), abs(180.0 - size - value)) <= _TOL and _TOL < value < 180.0 - _TOL


def annotate(tree: dict, payload: bytes | None, names, origin=None) -> int:
    """Fill ``sketch["stored_dimensions"]``; returns how many dimensions were read."""
    if not payload:
        return 0
    found, votes, points = [], defaultdict(Counter), Counter()
    ordered = sorted(names, key=lambda name: name.offset)
    for sketch, start, end in sr._regions(tree, names, payload, again=True):
        if _special(sketch):
            continue
        records = sr._sketch_records(payload, start, end)
        if records is None:
            continue
        sr._count_votes(payload, records, votes)
        rows = []
        for name in ordered:
            if start < name.offset < end:
                record = _record(payload, name)
                entries = _entries(payload, record[3], _KINDS[record[1]]) if record else None
                if entries:
                    rows.append((name.value, record, entries))
        if rows:
            found.append((sketch, records, rows))
    tags = sr._curve_tags(votes)
    if len(set(tags.values())) != len(tags):
        return 0                                         # two tags for one kind: not understood
    for _sketch, _records, rows in found:
        for _name, record, (entries, _at) in rows:
            if record[1] == 1:
                points.update(tag for tag, _handle in entries if tag not in tags)
    point_tag = points.most_common(1)[0][0] if points else None
    done = 0
    for sketch, (record_list, roster, lines, arcs), rows in found:
        segments, zero = sketch["segments"], sr.origin_points(payload, sketch, record_list.points, origin)
        owners = sr._owners(payload, (record_list, roster, lines, arcs), segments)

        def entity(tag, handle):
            """(role, geometry, entity in the rebuild form)"""
            role = tags.get(tag) or ("point" if tag == point_tag else None)
            if role in ("line", "arc"):
                pool = lines if role == "line" else arcs
                shape = lm._emit_curve(payload, pool[handle], roster)[0] if handle < len(pool) else None
                where = sr._segment_of(shape, segments)
                return (role, shape, where) if where is not None else None
            if role == "point":
                if handle in zero:
                    return role, (0.0, 0.0), "origin"
                at = roster[handle] if handle < len(roster) else None
                where = owners[handle][0] if owners.get(handle) else sr._point_of(at, segments)
                return (role, at, where) if where is not None else None
            return None

        out, used = [], Counter(name for name, _record, _entries in rows)
        for name, (value_at, kind, driving, _first), (entries, after) in rows:
            value = struct.unpack_from("<d", payload, value_at)[0]
            items = [entity(*entry) for entry in entries]
            if used[name] != 1 or None in items or not math.isfinite(value):
                continue
            row = {"name": name, "driving": driving, "a": items[0][2],
                   "b": items[1][2] if len(items) > 1 else None}
            if kind in (3, 15):
                size = value * 1000.0
                if items[0][0] != "arc" or not _same(items[0][1]["radius"] * (2 if kind == 15 else 1), size):
                    continue
                row["kind"] = "Diameter" if kind == 15 else "Radius"
            elif kind == 2:
                size = math.degrees(value)
                if [item[0] for item in items] != ["line", "line"] or not _angle(items[0][1], items[1][1], size):
                    continue
                row["kind"] = "Angle"
            else:
                size = value * 1000.0
                if struct.unpack_from("<HH", payload, after) != (1, 1) or size <= _TOL:
                    continue
                row["kind"] = _distance(items[0], items[1], size)
                if row["kind"] is None:
                    continue
                for key, item in (("a", items[0]), ("b", items[1])):
                    if item[0] == "arc":
                        row[key] = [item[2], "center"]
            row["value"] = round(size, 9)
            out.append(row)
        if out:
            sketch["stored_dimensions"] = out
            done += len(out)
    return done


def complete(tree: dict, raw, payload: bytes | None, names) -> None:
    """The last step of reading a part: relations of the sketches that still have none, and all dimensions."""
    try:
        origin = sr.origin_number(raw, names)
        sr.annotate(tree, payload, names, origin, again=True, skip=_special)
        annotate(tree, payload, names, origin)
    except (struct.error, IndexError, KeyError, TypeError, ValueError):
        pass                                             # an unknown layout: the sketches stay as they are


__all__ = ["annotate", "complete"]
