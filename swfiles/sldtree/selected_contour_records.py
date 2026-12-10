"""Decode the bounded native Exercise 18 selected-region edge references."""

from argparse import ArgumentParser
from dataclasses import dataclass
from math import isclose, isfinite
from pathlib import Path, PureWindowsPath
from runpy import run_path
from struct import calcsize, pack, unpack_from


HERE = Path(__file__).resolve().parent
RF = "Contents/Config-0-ResolvedFeatures"
EDGE_NAMESPACE = bytes.fromhex("7dc39425ad49b254") * 2
TRIM_CLASSES = ("moSegmRightTrimEdgeIdRep_c", "moSegmLeftTrimEdgeIdRep_c")
SKETCH_ID = 26


def declaration(name):
    return pack("<3H", 0xffff, 1, len(name)) + name.encode("ascii")


def node_name(name):
    return b"\x04\x80\xff\xfe\xff" + bytes((len(name),)) + name.encode("utf-16-le")


@dataclass(frozen=True)
class SelectedRegion:
    offset: int
    edges: tuple[int, ...]
    trim_references: tuple[tuple[int, ...], ...]
    reference_headers: tuple[tuple[int, int, int], ...] = ()


class ContourCursor:
    def __init__(self, payload, start, limit, first_class, *, max_segment=15, split_edges=False):
        self.payload, self.offset, self.limit = payload, start, limit
        self.next_index = first_class
        self.classes = {}
        self.strings = {}
        self.external_objects = {}
        self.owner = None
        self.max_segment = max_segment
        self.split_edges = split_edges
        self.last_reference = ()

    def require(self, condition, message):
        if not condition:
            raise ValueError(f"{message} at expanded RF offset {self.offset}")

    def take(self, length):
        start = self.offset
        self.require(0 <= length <= self.limit - start, "Truncated selected-contour record")
        self.offset = start + length
        return self.payload[start:self.offset]

    def read(self, fields):
        layout = "<" + fields
        return unpack_from(layout, self.take(calcsize(layout)))

    def word(self):
        return self.read("H")[0]

    def peek_word(self):
        self.require(self.offset + 2 <= self.limit, "Missing CArchive pointer word")
        return unpack_from("<H", self.payload, self.offset)[0]

    def unicode(self):
        self.require(self.take(3) == b"\xff\xfe\xff", "Expected a short Unicode CString")
        units, = self.read("B")
        self.require(units < 240, "Unsupported CString width")
        return self.take(2 * units).decode("utf-16-le")

    def object(self, *permitted):
        tag = self.word()
        if tag == 0xffff:
            shape, length = self.read("2H")
            self.require(shape == 1 and 6 <= length <= 40, "Unexpected CArchive class declaration")
            name = self.take(length).decode("ascii")
            self.classes[self.next_index] = name
            self.next_index += 1
        else:
            self.require(tag & 0x8000 != 0, "Expected a CArchive class alias")
            name = self.classes.get(tag & 0x7fff)
        self.require(name in permitted, f"Unexpected class {name!r}, expected {permitted}")
        index = self.next_index
        self.next_index += 1
        return name, index

    def string_object(self):
        tag = self.peek_word()
        if tag < 0x8000:
            self.word()
            self.require(tag in self.strings, "Unexpected owner CString reference")
            return self.strings[tag]
        _, index = self.object("moCStringHandle_c")
        value = self.unicode()
        self.strings[index] = value
        return value

    def external_owner(self):
        tag = self.peek_word()
        if tag < 0x8000:
            self.word()
            self.require(tag in self.external_objects and self.external_objects[tag] == self.owner,
                         "Unexpected compact external-owner object reference")
            return
        _, index = self.object("moExtObject_c")
        path, title = self.string_object(), self.string_object()
        self.require(title and PureWindowsPath(path).stem == title, "The chooser owner path and title disagree")
        version, reserved, _ = self.read("HBI")
        self.require((version, reserved) == (2, 0), "Unexpected external-owner record header")
        self.require(all(self.unicode() == "" for _ in range(3)), "Unexpected external-owner strings")
        tail = self.take(18)
        self.require(tail[:14] == b"\0\x08" + bytes(12) and tail[14:] in (bytes(4), b"\xff" * 4),
                     "Unexpected external-owner selector state")
        self.require(self.unicode() == "Default" and self.take(16) == bytes(16), "Unexpected owner configuration")
        if self.owner is None:
            self.owner = path, title
        self.require(self.owner == (path, title), "Mixed document owners in one selected contour")
        self.external_objects[index] = self.owner

    def producer(self):
        self.object("moFR_c")
        self.external_owner()
        feature, stamp = self.read("2I")
        self.require(feature == SKETCH_ID and stamp > 0, "Selected edge is not owned by Sketch1 ID 26")

    def edge(self):
        self.object("moEdgeRef_c")
        reference_kind, flags, slots, selector, reserved = self.read("5I")
        measured_header = (reference_kind, flags, selector)
        ordinary = reference_kind == 1 and flags == 0 and selector in (0x304, 0x306)
        split = self.split_edges and ((reference_kind == 1 and flags == 0 and selector in (4, 6)) or
                                      (reference_kind == 8 and flags < 8 and selector == 0x304))
        self.require((slots, reserved) == (5, 0) and (ordinary or split), "Unexpected native edge-reference width")
        self.last_reference = measured_header
        self.require(self.take(16) == EDGE_NAMESPACE and self.word() == 0,
                     "Wrong native edge-reference namespace")
        self.object("moSimpleSurfIdRep_c")
        self.require(self.word() == 0, "Unsupported simple surface reference mode")
        self.producer()
        self.require(self.read("I") == (0,) and self.word() == 0, "Invalid simple surface identity trailer")
        trims = []
        for _ in range(3):
            self.object(*TRIM_CLASSES)
            self.require(self.word() == 0, "Unsupported trim-edge reference mode")
            self.producer()
            segment, instance = self.read("2I")
            self.require(1 <= segment <= self.max_segment and instance == 0, "Unsupported sketch segment reference")
            trims.append(segment)
        self.require(self.take(16) == bytes(8) + pack("<2I", 17000, 0), "Invalid edge-reference trailer")
        return tuple(trims)

    def region(self, count):
        offset = self.offset
        self.object("moOneContour_c")
        self.require(self.word() == count, "Unexpected selected-region edge count")
        references, headers = [], []
        for _ in range(count):
            references.append(self.edge())
            headers.append(self.last_reference)
        edges = tuple(items[0] for items in references)
        unique_boundaries = set(zip(references, headers)) if self.split_edges else set(edges)
        self.require(len(unique_boundaries) == count, "Duplicate selected-region boundary edge")
        return SelectedRegion(offset, edges, tuple(references), tuple(headers))

    def bounds_header(self):
        self.object("moBBoxCenterData_c")
        kind, x, y, z, diagonal = self.read("I4d")
        self.require(kind == 1 and all(isfinite(value) for value in (x, y, z, diagonal)) and diagonal > 0,
                     "Unexpected contour bounds header")
        return x, y, z, diagonal


def _outside(payload):
    summary = payload[:6]
    if summary not in (pack("<IH", 110, 19), pack("<IH", 111, 20)):
        raise ValueError("Unsupported top-level archive map")
    shift = 4 if summary == pack("<IH", 111, 20) else 0
    group_marker, chooser_marker = (declaration(name) for name in ("moOneContour_c", "moContourChooser_c"))
    if payload.count(group_marker) != 1 or payload.count(chooser_marker) != 1:
        raise ValueError("Expected one selected-sketch declaration and one chooser declaration")
    start, chooser = payload.index(group_marker), payload.index(chooser_marker)
    gap = chooser - start
    compact = shift == 4 and 1900 <= gap <= 2400
    if not 23000 <= start <= 25000 or not (compact or 4000 <= gap <= 4600):
        raise ValueError("Unsupported occupied space for this measured contour layout")
    if payload[start - 6:start] != pack("<IH", 100001, 1):
        raise ValueError("Expected exactly one selected sketch-tail group")
    boss_marker = declaration("moExtrusion_c")
    boss = payload.index(boss_marker, chooser + len(chooser_marker))
    boss_header = payload[boss + len(boss_marker):boss + 90]
    if (not boss_header.startswith(node_name("Boss-Extrude1")) or len(boss_header) != 90 - len(boss_marker)
            or payload[boss + 79:boss + 81] != pack("<H", 183 + shift)):
        raise ValueError("The selected regions are not followed by the measured Boss-Extrude1 and Sketch1 binding")
    cursor = ContourCursor(payload,start,boss,first_class=340 + shift)
    group = cursor.region(8)
    if cursor.word() != 1:
        raise ValueError("Expected one selected sketch-tail bounds object")
    first_bounds = cursor.bounds_header()
    ending = cursor.take(32)
    if ending[-6:] != pack("<HI", 1, 100000) or cursor.take(2) != pack("<H", 0x80ba + shift):
        raise ValueError("Expected sketch region ID 100000 followed by the original line support")
    if (cursor.next_index != (430 if compact else 457 + shift) or
            payload[cursor.offset + 10:cursor.offset + 14] != pack("<2H", 0x80b3 + shift, 0x802b)):
        raise ValueError("The sketch support does not have the measured class roster")
    cursor.offset, cursor.next_index = chooser, 433 if compact else 460 + shift
    cursor.object("moContourChooser_c")
    if cursor.word() != 1:
        raise ValueError("Expected one region in the first boss chooser")
    selected = cursor.region(8)
    if cursor.word() != 1 or cursor.bounds_header() != first_bounds:
        raise ValueError("The duplicated outside selector lost its bounds agreement")
    if not (group.edges == selected.edges == (4, 3, 2, 1, 8, 7, 6, 5) and
            group.trim_references == selected.trim_references):
        raise ValueError("The selected region does not trace the expected outside slot and all four original bores")
    return group, selected, cursor, compact


def explicit_outside(payload):
    """Return the validated outside selector and sketch group."""
    group, selected, _cursor, _compact = _outside(payload)
    return group, selected


def _annulus(cursor, group_number, owner_index, *, terminal=False):
    region = cursor.region(2)
    cursor.require(cursor.word() == 1, "Expected one exact annular bounds object")
    x, y, z, diagonal = cursor.bounds_header()
    tail = cursor.take(26)
    cursor.require(tail == pack("<IHI12xI", 1, owner_index, group_number, 0 if terminal else 1),
                   "Unexpected annular bounds ownership")
    expected_edges = (4 + group_number, 11 + group_number)
    cursor.require(region.edges == expected_edges and region.trim_references == tuple((edge,) * 3 for edge in expected_edges),
                   "Annular contour points at the wrong original/inner bore pair")
    centers = (0.06433941090877615, 0.020478801107224796)
    expected = (centers[0] if group_number <= 2 else -centers[0],
                centers[1] if group_number % 2 else -centers[1], 0.0, 0.0282842712474619)
    cursor.require(all(isclose(actual, value, abs_tol=1e-13, rel_tol=0)
                       for actual, value in zip((x, y, z, diagonal), expected, strict=True)),
                   "The annular bounds disagree with their measured quadrant")
    return region


def two_boss_contours(payload):
    """Return outside selector and the four annuli, each joined to its native region ID."""
    if not payload.startswith(pack("<IH", 111, 20)):
        raise ValueError("Expected the measured two-boss archive map")
    _, outside, cursor, compact = _outside(payload)
    owner_marker = pack("<H", 0x80ba) + node_name("Sketch1<3>")
    if payload.count(owner_marker) != 1 or payload.count(node_name("Boss-Extrude2")) != 1:
        raise ValueError("Expected the second boss and its one shared Sketch1 occurrence")
    alias = payload.index(owner_marker)
    second = payload.index(node_name("Boss-Extrude2"))
    if not 0 < alias - second <= 100:
        raise ValueError("The shared Sketch1 occurrence is not in Boss-Extrude2")
    at = alias + 207
    if payload[at - 6:at] != pack("<IH", 2, 187):
        raise ValueError("Invalid second boss binding to authoritative Sketch1")
    owner_index = 602 if compact else 666
    cursor.offset, cursor.limit, cursor.next_index = at, len(payload), owner_index + 2
    cursor.object("moContourChooser_c")
    cursor.require(cursor.word() == 4, "Expected four annular contour selections")
    annuli = {100000 + number - 1: _annulus(cursor,number,owner_index) for number in range(1, 5)}

    context = cursor.take(22)
    cursor.require(context == pack("<I H I I H I H", 1, owner_index, 0, 1, 0, 0 if compact else 2, 3),
                   "Unexpected second chooser tail")
    cursor.require(cursor.take(12) == pack("<2HiI", 0x80be, 0, -1, 0), "Unexpected second sketch line support")
    cursor.require(cursor.read("IH") == (100004, 4), "Expected four persisted shared-sketch region groups")
    cursor.next_index += 1  # The line handle above consumes one archive object index.
    # The normalized native re-save keeps the group IDs but serializes their second copies in a different order.
    order = (2, 3, 4, 1) if compact and len(payload) == 37681 else (4, 3, 1, 2) if compact else (3, 4, 1, 2)
    for number in order:
        group = _annulus(cursor,number,owner_index,terminal=number == 2)
        identity = 100000 + number - 1
        cursor.require(cursor.read("HI") == (1, identity), "Unexpected persistent region-group ID")
        cursor.require(group.trim_references == annuli[identity].trim_references,
                       "Second boss chooser and shared-sketch group disagree")
    return outside, annuli


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("parts", type=Path, nargs="+")
    read = run_path(str(HERE.parents[2] / "standalone-feature-writer.py"))["read_archive"]
    for part in parser.parse_args().parts:
        payload = read(part).streams[RF].expanded
        if payload.startswith(pack("<IH", 111, 20)):
            outside, annuli = two_boss_contours(payload)
            print(f"{part.name}: outside {outside.edges}; "
                  f"annuli {[(identity, region.edges) for identity, region in annuli.items()]}")
        else:
            group, selected = explicit_outside(payload)
            print(f"{part.name}: sketch group ID 100000 at {group.offset}, first boss chooser region at {selected.offset}, "
                  f"Sketch1 ID {SKETCH_ID}, outside boundary segments {selected.edges}")
