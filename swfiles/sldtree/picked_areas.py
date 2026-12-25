# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read which closed areas of a sketch a feature uses ("Selected Contours").

A feature that uses only some areas of its sketch stores a contour chooser in the sketch object it works on
(the sketch itself for its first user, a hidden copy such as "Sketch1<3>" for a later one).  Each picked
area is stored as

  * the edges around it, in order; every edge names its own sketch segment and the two segments it ends on;
  * the centre and the diagonal of its bounding box in model space.

A segment number is the u32 eight bytes before the segment's marker.  Construction lines that run through
an area appear as extra edges without a number.  Nothing here is guessed: a chooser that does not read
through to its last area with these exact layouts is left out, and the caller keeps its own choice.
"""

import bisect
import math
from struct import calcsize, error as StructError, pack, unpack_from


__all__ = ["annotate_picked_areas", "read_choosers"]

_PAIR = pack("<2d", 1e100, 1e100)
_CHOOSER = b"moContourChooser_c"
_CONTOUR = b"moOneContour_c"
_EDGE = b"moEdgeRef_c"
_PLAIN = "moSimpleSurfIdRep_c"
_STRING = b"\xff\xfe\xff"
_MOST = 2000                # areas in a chooser and edges round an area
_TOP_NUMBER = 1_000_000     # feature and segment numbers


class _Unread(ValueError):
    pass


class _Cursor:
    def __init__(self, payload, offset):
        self.payload, self.offset = payload, offset

    def read(self, fields):
        values = unpack_from("<" + fields, self.payload, self.offset)
        self.offset += calcsize("<" + fields)
        return values if len(values) > 1 else values[0]

    def token(self):
        """A class name (declared here), a class token (high bit), an object index, or 0 for none."""
        word = self.read("H")
        if word != 0xFFFF:
            return word
        schema, length = self.read("2H")
        name = self.payload[self.offset:self.offset + length]
        if schema != 1 or not 4 <= length <= 60 or len(name) != length or not name.isascii():
            raise _Unread("class declaration")
        self.offset += length
        return name.decode("ascii")

    def text(self):
        if self.payload[self.offset:self.offset + 3] != _STRING:
            raise _Unread("string")
        units = self.payload[self.offset + 3]
        if units >= 0xFF:
            raise _Unread("long string")
        self.offset += 4 + 2 * units

    def is_new(self):
        """Read an object pointer; True when the object's body follows."""
        token = self.token()
        if token == 0:
            raise _Unread("missing object")
        return isinstance(token, str) or bool(token & 0x8000)

    def owner(self):
        """The part, configuration and feature an entity name belongs to: the feature's number."""
        if not self.is_new():
            raise _Unread("producer")
        if self.is_new():
            for _ in range(2):              # file path, document name
                if self.is_new():
                    self.text()
            if self.read("H") != 2:
                raise _Unread("document")
            self.offset += 5
            for _ in range(3):
                self.text()
            skip = next((n for n in (17, 18)
                         if self.payload[self.offset + n:self.offset + n + 3] == _STRING), None)
            if skip is None:
                raise _Unread("configuration")
            self.offset += skip
            self.text()
            skip = 12 if unpack_from("<I", self.payload, self.offset + 12)[0] else 16
            if any(self.payload[self.offset:self.offset + skip]):
                raise _Unread("configuration tail")
            self.offset += skip
        feature, _stamp = self.read("2I")
        if not 0 < feature < _TOP_NUMBER:
            raise _Unread("feature number")
        return feature

    def name(self, plain):
        """(class token, feature number, segment number or None) of one entity name."""
        token = self.token()
        if self.read("H"):
            raise _Unread("entity name")
        feature = self.owner()
        if plain:
            self.read("I")
            return token, feature, None
        segment, copy = self.read("2I")
        if not 0 < segment < _TOP_NUMBER or copy >= _TOP_NUMBER:
            raise _Unread("segment number")
        return token, feature, segment


def _loops(edges):
    """Split the edges round an area into closed loops (its outline, then its holes): in a loop every edge ends
    on the segments of the edges before and after it."""
    loops, start = [], 0
    while start < len(edges):
        for stop in range(start + 1, len(edges) + 1):
            loop = edges[start:stop]
            if all(sorted(ends, key=str) == sorted((loop[i - 1][0], loop[(i + 1) % len(loop)][0]), key=str)
                   for i, (_own, ends) in enumerate(loop)):
                break
        else:
            raise _Unread("edge order")
        loops.append([own for own, _ends in loop])
        start = stop
    return loops


class _Reader:
    def __init__(self, payload):
        self.payload = payload
        self.plain = {}         # class token -> True for a name without a segment number

    def _names(self, offset, count, found, readings):
        """Every way to read `count` names from offset. Which class a token stands for is not known at its
        first use, so both bodies are tried; only one of them ends the record properly."""
        if len(readings) > 1:
            return
        if not count:
            tail = self.payload[offset:offset + 16]
            if len(tail) < 16 or any(tail[:8]):
                return
            release, rest = unpack_from("<2I", tail, 8)
            end = offset + (16 if 5000 <= release <= 60000 and release % 500 == 0 and not rest else 8)
            if unpack_from("<H", self.payload, end)[0]:
                readings.append((end, found))
            return
        cursor = _Cursor(self.payload, offset)
        token = cursor.token()
        if token == 0:
            return self._names(cursor.offset, count - 1, found + (None,), readings)
        if isinstance(token, str):
            ways = (token == _PLAIN,)
        elif not token & 0x8000:
            return None
        elif token in self.plain:
            ways = (self.plain[token],)
        else:
            ways = (True, False)
        for plain in ways:
            cursor = _Cursor(self.payload, offset)
            try:
                name = cursor.name(plain)
                self._names(cursor.offset, count - 1, found + (name,), readings)
            except (_Unread, StructError, IndexError):
                continue
        return None

    def edge(self, offset):
        """One edge of an area: (end offset, own segment, the segments at its ends, feature number)."""
        cursor = _Cursor(self.payload, offset)
        token = cursor.token()
        if not (token == _EDGE.decode() or isinstance(token, int) and token & 0x8000):
            raise _Unread("edge")
        alike, which, slots, kind, zero = cursor.read("5I")
        if not 0 <= which < alike <= _MOST or slots not in (4, 5) or kind & ~0x302 != 4 or zero:
            raise _Unread("edge header")
        if self.payload[cursor.offset:cursor.offset + 18] != _PAIR + b"\0\0":
            raise _Unread("edge pair")
        readings = []
        self._names(cursor.offset + 18, slots, (), readings)
        if len(readings) != 1:
            raise _Unread("edge names")
        end, names = readings[0]
        for name in names:
            if name is not None and isinstance(name[0], int):
                self.plain[name[0]] = name[2] is None
        if names[0] is None or names[0][2] is not None or any(name is None for name in names[2:]):
            raise _Unread("edge name order")
        # five names: the feature, none, both ends, the segment itself; four: the feature, the segment, both ends
        if slots == 5:
            if names[1] is not None or names[4][2] is None:
                raise _Unread("edge name order")
            own, ends = names[4], names[2:4]
        else:
            if names[1] is None or names[1][2] is not None:
                raise _Unread("edge name order")
            own, ends = names[1], names[2:4]
        features = {name[1] for name in names if name is not None}
        if len(features) != 1:
            raise _Unread("edges of two sketches")
        return end, own[2], (ends[0][2], ends[1][2]), features.pop()

    def area(self, offset):
        """One area: (end offset, edges, feature number, centre and diagonal in mm)."""
        cursor = _Cursor(self.payload, offset)
        token = cursor.token()
        if not (token == _CONTOUR.decode() or isinstance(token, int) and token & 0x8000):
            raise _Unread("area")
        count = cursor.read("H")
        if not 0 < count <= _MOST:
            raise _Unread("edge count")
        edges, features, at = [], set(), cursor.offset
        for _ in range(count):
            at, own, ends, feature = self.edge(at)
            edges.append((own, ends))
            features.add(feature)
        if len(features) != 1:
            raise _Unread("edges of two sketches")
        loops = _loops(edges)
        cursor = _Cursor(self.payload, at)
        if cursor.read("H") != 1:
            raise _Unread("area box")
        token = cursor.token()
        if not (token == "moBBoxCenterData_c" or isinstance(token, int) and token & 0x8000):
            raise _Unread("area box")
        one, *box = cursor.read("I4d")
        if one != 1 or not all(math.isfinite(value) and abs(value) < 1e6 for value in box) or box[3] <= 0:
            raise _Unread("area box")
        cursor.offset += 26
        if cursor.offset > len(self.payload):
            raise _Unread("area end")
        return cursor.offset, loops, features.pop(), [1000.0 * value for value in box[:3]], 1000.0 * box[3]

    def chooser(self, offset):
        """All areas of the chooser whose count stands at offset."""
        cursor = _Cursor(self.payload, offset)
        count = cursor.read("H")
        if not 0 < count <= _MOST:
            raise _Unread("area count")
        areas, at = [], cursor.offset
        for _ in range(count):
            at, loops, feature, center, diagonal = self.area(at)
            areas.append({"feature": feature, "loops": loops, "center": center, "diagonal": diagonal})
        if len({area["feature"] for area in areas}) != 1:
            raise _Unread("areas of two sketches")
        return areas


def _chooser_counts(payload):
    """Offsets of the area counts of all choosers: behind the class name, or behind the class's token."""
    named = pack("<3H", 0xFFFF, 1, len(_CHOOSER)) + _CHOOSER
    first = payload.find(named)
    if first < 0:
        return
    yield first + len(named)
    edge_named = pack("<3H", 0xFFFF, 1, len(_EDGE)) + _EDGE
    at = payload.find(_PAIR)
    while at >= 0:
        # token of the chooser, count, token of the area, count, token of the edge, header, pair
        start = at - 20
        start -= len(edge_named) if payload[start - len(edge_named):start] == edge_named else 2
        if start >= 10:
            chooser, areas, contour, edges = unpack_from("<4H", payload, start - 8)
            listed = unpack_from("<H", payload, start - 10)[0] == 1 and areas == 1 and 0x86A0 <= chooser < 0x9000
            if (chooser & 0x8000 and chooser != 0xFFFF and contour & 0x8000 and contour != 0xFFFF and areas and edges
                    and not listed):        # listed: an area of the sketch's own list, behind its number 100000 + n
                yield start - 6
        at = payload.find(_PAIR, at + 16)


def read_choosers(payload, names):
    """{object name of the sketch or its copy: its picked areas}."""
    if _CHOOSER not in payload:
        return {}
    owners = sorted((name.offset, name.value) for name in names if name.object_id is not None)
    offsets = [offset for offset, _name in owners]
    reader, found, spoiled = _Reader(payload), {}, set()
    for count_at in sorted(set(_chooser_counts(payload))):
        index = bisect.bisect_right(offsets, count_at) - 1
        if index < 0:
            continue
        owner = owners[index][1]
        try:
            areas = reader.chooser(count_at)
        except (_Unread, StructError, IndexError):
            continue
        if owner in found:
            spoiled.add(owner)
        found[owner] = areas
    return {owner: areas for owner, areas in found.items() if owner not in spoiled}


def annotate_picked_areas(tree, payload, names):
    """Give every feature that uses picked areas of its sketch the list "picked_areas":
    {"segments": the sketch segments round the area, "model_edges": True when it also ends on edges of the model,
    "center", "diagonal": its box in model space, mm}."""
    numbers = {}
    for item in tree["features"]:
        by_number = {}
        for segment in (item.get("sketch") or {}).get("segments", ()):
            for number in {segment.pop("native_id", None), *segment.pop("native_twins", ())} - {None, 0}:
                by_number[number] = None if number in by_number else segment["index"]
        numbers[item["name"]] = by_number
    copies = [(item, item.pop("native_sketch_copy", None)) for item in tree["features"]]
    choosers = read_choosers(payload, names)
    if not choosers:
        return
    objects = {name.object_id: name.value for name in names if name.object_id is not None}
    used = set()
    for item, copy in copies:
        if item.get("type") == "ProfileFeature":
            continue
        base = item.get("native_shared_sketch") or next(
            (parent for parent in item.get("parents", ()) if numbers.get(parent)), None)
        if base is None:
            continue
        if copy is None and base in used:
            continue                # a later user without a copy of its own: not a layout seen so far
        used.add(base)
        areas = choosers.get(copy or base)
        if not areas or any(objects.get(area["feature"]) != base for area in areas):
            continue
        picked = []
        for area in areas:
            around = {number for loop in area["loops"] for number in loop if number is not None}
            segments = {numbers[base].get(number, -1) for number in around}
            if not segments - {-1} or None in segments:
                break
            # a number the sketch does not have is an edge of the model the area ends on
            picked.append({"segments": sorted(segments - {-1}), "model_edges": -1 in segments,
                           "center": area["center"], "diagonal": area["diagonal"]})
        else:
            item["picked_areas"] = picked
