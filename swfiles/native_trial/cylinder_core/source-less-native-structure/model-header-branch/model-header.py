"""Serialize the observed version-17000 single-configuration part ModelHeader."""

from argparse import ArgumentParser
from dataclasses import dataclass, replace
from enum import IntEnum
from math import isfinite, sqrt
from pathlib import Path, PureWindowsPath
from runpy import run_path
from struct import pack


BRANCH = Path(__file__).resolve().parent
WORK = BRANCH.parent.parent
STREAM_NAME = "Contents/Config-0-ModelHeader"
TEMPLATE_TIME = 1792477983
DOCUMENT_TIME = 1795852175
FEATURE_TIME = 1795852177
SNAPSHOT_TIME = 1795852178


class Archive:
    """The independently scoped MFC class/object map used in this header."""

    def __init__(self):
        self.data = bytearray()
        self.classes = {}
        self.next_index = 1

    def object(self, name, schema=1):
        identity = (name, schema)
        if identity in self.classes:
            self.write("H", 0x8000 | self.classes[identity])
        else:
            raw = name.encode("ascii")
            self.write("3H", 0xffff, schema, len(raw))
            self.data.extend(raw)
            self.classes[identity] = self.next_index
            self.next_index += 1
        self.next_index += 1
        if self.next_index >= 0x7fff:
            raise ValueError("MFC short object map is full")

    def write(self, layout, *values):
        self.data.extend(pack("<" + layout, *values))

    def string(self, value):
        raw = value.encode("utf-16le")
        count = len(raw) // 2
        if count >= 255:
            raise ValueError("Only the short Unicode CString form is supported")
        self.write("4B", 0xff, 0xfe, 0xff, count)
        self.data.extend(raw)

    def zeroes(self, count):
        self.data.extend(bytes(count))


class Event(IntEnum):
    CREATED = 0
    MODIFIED = 1
    DELETED = 2


@dataclass(frozen=True, slots=True)
class Stamp:
    event: Event
    time: int
    sequence: int = 0


@dataclass(frozen=True, slots=True)
class ObjectLog:
    object_id: int
    name: str
    stamps: tuple[Stamp, ...]


@dataclass(frozen=True, slots=True)
class Header:
    path: str
    title: str
    configuration: str
    author: str
    log: tuple[ObjectLog, ...]
    next_object_id: int
    template_time: int
    revision: int
    document_time: int
    snapshot_time: int
    radius_mm: float
    depth_mm: float


def cylinder_cache(radius_mm, depth_mm):
    if not all(isfinite(value) and value > 0.0 for value in (radius_mm, depth_mm)):
        raise ValueError("Radius and depth must be finite positive millimetre values")
    radius = radius_mm / 1000.0
    depth = depth_mm / 1000.0
    center_z = depth / 2
    enclosing_radius = sqrt(radius * radius * 2 + center_z * center_z)
    return center_z, radius, radius, depth, -radius, -radius, 0.0, enclosing_radius


def encode(header):
    """Write a ModelHeader from fields, using no original serialized records."""
    ids = [item.object_id for item in header.log]
    if ids != sorted(set(ids)) or any(not 0 <= value < header.next_object_id for value in ids):
        raise ValueError("Expected unique ordered object IDs below the next object ID")
    archive = Archive()
    archive.object("moHeader_c")
    archive.write("I", 1)
    for string in (header.author, ""):
        archive.object("su_CStringArray", schema=0)
        archive.write("H", 1)
        archive.string(string)

    archive.object("suObList")
    archive.write("H", len(header.log))
    for item in header.log:
        archive.object("moLogs_c")
        archive.write("H", len(item.stamps))
        for stamp in item.stamps:
            archive.object("moStamp_c")
            archive.write("HII", stamp.event, stamp.sequence, stamp.time)
            archive.string(stamp.event.name.title())
        archive.write("I", item.object_id)
        archive.string(item.name)
    archive.write("IIHI", header.template_time, header.next_object_id, 0, header.revision)

    archive.object("moExtObject_c")
    archive.object("moCStringHandle_c")
    archive.string(header.path)
    archive.object("moCStringHandle_c")
    archive.string(header.title)
    archive.write("HBI", 2, 0, header.document_time)
    for _ in range(3):
        archive.string("")
    archive.write("BBIIIi", 0, 8, header.snapshot_time, 1, 0, -1)
    archive.string(header.configuration)

    # Fixed fields of the observed single-model tail whose meanings are still unknown.
    archive.zeroes(16)
    archive.write("I", 107)
    archive.zeroes(8)
    archive.write("I", header.document_time)
    archive.zeroes(18)
    archive.write("II", 4, header.snapshot_time)
    archive.object("suObList")
    archive.write("H", 0)
    archive.zeroes(8)
    archive.write("I", 1)
    archive.zeroes(16)
    archive.write("8d", *cylinder_cache(header.radius_mm, header.depth_mm))
    archive.write("3iI", -1, -1, -1, 2)
    archive.zeroes(40)
    archive.write("I", 1)
    archive.zeroes(16)
    archive.write("I", 1)
    return bytes(archive.data)


def cylinder_header(path, author, radius_mm, depth_mm):
    roles = (
        (0, "Part1"), (1, "Annotations"), (2, "Front Plane"), (3, "Top Plane"),
        (4, "Right Plane"), (5, "Origin"), (6, "Lights and Cameras"), (7, "Design Binder"),
        (8, "Comments"), (9, "Solid Bodies"), (10, "Surface Bodies"), (11, "Material <not specified>"),
        (12, "Ambient"), (13, "Directional1"), (14, "Directional2"), (15, "Directional3"),
        (16, "Equations"), (17, "Notes"), (18, "Notes1___EndTag___"), (21, "Markups"),
        (22, "Sensors"), (23, "Favorites"), (24, "History"), (25, "Selection Sets"),
        (26, "Sketch1"), (33, "Boss-Extrude1"),
    )
    times = (TEMPLATE_TIME,) * 17 + (DOCUMENT_TIME,) * 7 + (FEATURE_TIME,) * 2
    modified = {2, 3, 4, 5, 11, 26}
    logs = []
    for (object_id, name), time in zip(roles, times, strict=True):
        stamps = (Stamp(Event.CREATED, time),)
        if object_id in modified:
            stamps += (Stamp(Event.MODIFIED, time),)
        logs.append(ObjectLog(object_id, name, stamps))
    return Header(path, PureWindowsPath(path).stem, "Default", author, tuple(logs), 34,
                  TEMPLATE_TIME, 134, DOCUMENT_TIME, SNAPSHOT_TIME, radius_mm, depth_mm)


def write_binary(path, data):
    with path.open("xb") as output:
        output.write(data)


def write_controls(baseline, header, destination):
    api = run_path(str(WORK / "standalone-feature-writer.py"))
    source = api["read_archive"](baseline)
    stream = source.streams[STREAM_NAME]
    if len(source.streams) != 16:
        raise ValueError("Expected the checked 16-stream delta-free cylinder")

    exact = encode(replace(header, radius_mm=10.0, depth_mm=15.0))
    if exact != stream.expanded:
        for offset, (want, found) in enumerate(zip(stream.expanded, exact)):
            if want != found:
                raise ValueError(f"Header mismatch at {offset:#x}, expected {want:#04x}, found {found:#04x}")
        raise ValueError(f"Header lengths differ, expected {stream.size}, found {len(exact)}")

    pruned = tuple(replace(record, stamps=record.stamps[:1]) for record in header.log)
    controls = {
        "01-generated-model-header-current-bounds": encode(header),
        "02-generated-model-header-creation-only": encode(
            replace(header, radius_mm=10.0, depth_mm=15.0, log=pruned)),
    }
    for name, replacement in controls.items():
        data = api["rewrite_archive"](source, {STREAM_NAME: replacement}, relocate=True)
        result = api["parse_archive"](data)
        if tuple(source.streams) != tuple(result.streams):
            raise ValueError("Stream order or inventory changed")
        for entry, value in result.streams.items():
            old = source.streams[entry]
            if entry == STREAM_NAME:
                if value.expanded != replacement or replacement == old.expanded:
                    raise ValueError("Expected a new expanded ModelHeader")
            elif source.data[old.local:old.end] != result.data[value.local:value.end]:
                raise ValueError(f"Untargeted local record changed for {entry}")
        output = destination / f"{name}.SLDPRT"
        write_binary(output, data)
        print(f"{name}: {len(replacement)} ModelHeader bytes in {len(data)} archive bytes")
    raw = destination / "byte-exact-generated-native-model-header.bin"
    write_binary(raw, exact)
    print(f"{raw.name}: {len(exact)} bytes, exactly equal to the native stream")


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("model_path", help="Windows model path to encode in the document owner")
    parser.add_argument("output", type=Path, help="Output .bin or existing directory with --native-controls")
    parser.add_argument("--author", default="FreeCAD user")
    parser.add_argument("--radius-mm", type=float, default=7.85)
    parser.add_argument("--depth-mm", type=float, default=23.65)
    parser.add_argument("--native-controls", type=Path,
                        help="Verified 16-stream native part to wrap the generated streams for inspection")
    args = parser.parse_args()
    header = cylinder_header(args.model_path, args.author, args.radius_mm, args.depth_mm)
    if args.native_controls:
        write_controls(args.native_controls, header, args.output)
    else:
        write_binary(args.output, encode(header))


if __name__ == "__main__":
    main()
