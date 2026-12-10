"""Read legacy .SLDBLK sketch geometry and edit the measured marker circle."""

from argparse import ArgumentParser
from dataclasses import asdict, dataclass
import json
from math import dist, isfinite
from pathlib import Path
from struct import pack, unpack_from

from swfiles.sw2fc.cfb import CompoundFile, ENDOFCHAIN


DEFINITION = "Contents/Definition"
VERSION = "_MO_VERSION_2669/History"
ENTITY_HEAD = bytes.fromhex("ff ff 07 00 01 ff ff ff ff")
MAX_FILE_BYTES = 8 * 1024 * 1024


@dataclass(frozen=True)
class Line:
    start: int
    end: int
    native_style: int


@dataclass(frozen=True)
class Circle:
    radial_point: int
    center: int
    radius_mm: float


@dataclass(frozen=True)
class Block:
    points_mm: tuple[tuple[float, float], ...]
    lines: tuple[Line, ...]
    circles: tuple[Circle, ...]
    notes_present: bool


def require(condition, message):
    if not condition:
        raise ValueError(message)


def declaration(data, name):
    marker = pack("<HHH", 0xffff, 1, len(name)) + name.encode("ascii")
    require(data.count(marker) == 1, f"Expected one native {name} class")
    return data.index(marker) + len(marker)


def entity_list(data, at):
    require(0 <= at <= len(data) - 14, "Entity table extends outside the native stream")
    count, a, b, c, first_id = unpack_from("<IHHHI", data, at)
    require((a, b, c) == (0, 0, 0) and 0 <= count <= 128 and bool(first_id) == bool(count),
            "Unsupported entity table header")
    return count, at + 14


def entity_style(data, at):
    require(data[at:at + 9] == ENTITY_HEAD and data[at + 19:at + 23] == b"\x05\x00\x01\x00",
            "Unexpected sketch entity class or locus")
    style = unpack_from("<H", data, at + 23)[0]
    require(style in (1, 2), "Unsupported sketch entity style")
    require(unpack_from("<I", data, at + 31)[0] == {1: 4, 2: 12}[style],
            "Unexpected style and entity tag pairing")
    return style


def inspect(compound):
    require(VERSION in compound.paths, "Expected the observed legacy version 2669 block archive")
    data = compound.read(DEFINITION)
    definition = declaration(data, "moBlockDef_c")
    profile = declaration(data, "moProfileFeature_c")
    points_at = declaration(data, "sgSketch")
    placement = declaration(data, "moBlockInst_c")
    require(definition < profile < points_at < placement
            and declaration(data, "moDisplayBlockInst_c") < placement,
            "Expected one block definition, profile, and displayed instance")
    point_count, point_record = entity_list(data, points_at)
    require(point_count >= 2, "A block needs a geometry point table")
    points_end = point_record + point_count * 120
    require(points_end < placement, "Point table extends outside the block definition")
    meters = []
    offsets = []
    ids = []
    for at in range(point_record, points_end, 120):
        require(entity_style(data, at) == 1 and data[at + 42:at + 44] == b"\x1e\0"
                and data[at + 70:at + 74] == b"\xfe\xff\xff\xff",
                "Unrecognized legacy planar point")
        coord = unpack_from("<2d", data, at + 44)
        require(all(isfinite(value) and abs(value) < 1 for value in coord),
                "Invalid planar point coordinates")
        ids.append(unpack_from("<I", data, at - 4)[0])
        meters.append(coord)
        offsets.append(at + 44)
    require(set(ids) == set(range(1, point_count + 1)), "Unexpected point ID table")

    line_count, line_record = entity_list(data, points_end - 10)
    line_end = line_record + line_count * 68
    require(line_end < placement, "Line table extends outside the block definition")
    lines = []
    for index, at in enumerate(range(line_record, line_end, 68), 1):
        style = entity_style(data, at)
        start, end, curve, marker = unpack_from("<HHId", data, at + 42)
        require(curve == 0 and marker == -1 and max(start, end) < point_count
                and dist(meters[start], meters[end]) > 1e-10
                and unpack_from("<I", data, at - 4)[0] == index,
                "Unrecognized legacy line and point references")
        lines.append(Line(start, end, style))

    circle_count, at = entity_list(data, line_end - 2)
    require(0 <= circle_count <= 1, "Unsupported circle table")
    circles = []
    if circle_count:
        entity_style(data, at)
        start, end, curve, marker, sense, center, *trailer = unpack_from("<HHIdiH4i", data, at + 42)
        require(curve == 0 and marker == -1 and start == end and sense in (1, -1)
                and max(start, center) < point_count and trailer == [-2] * 4,
                "Expected a full circle with indexed radial and center points")
        radius = dist(meters[start], meters[center])
        require(radius > 1e-10, "Invalid circle radius")
        circles.append(Circle(start, center, radius * 1000))
    require(line_count or circle_count, "Expected editable block geometry")
    return (Block(tuple((x * 1000, y * 1000) for x, y in meters), tuple(lines), tuple(circles),
                  b"moDisplayNote_c" in data[:profile]), tuple(offsets), tuple(meters))


def open_block(path):
    path = Path(path)
    require(path.suffix.casefold() == ".sldblk" and path.stat().st_size <= MAX_FILE_BYTES,
            "Expected a legacy .SLDBLK smaller than 8 MiB")
    return CompoundFile(path.read_bytes())


def read(path):
    return inspect(open_block(path))[0]


def replace_definition_range(compound, offset, replacement):
    record = compound.paths[DEFINITION]
    size, sector_size = record["size"], compound.sector_size
    require(compound.mini_cutoff <= size and 0 <= offset <= size - len(replacement),
            "Expected an in-place range in a standard CFB stream")
    sector = record["start"]
    chain = []
    seen = set()
    for _ in range((size + sector_size - 1) // sector_size):
        require(0 <= sector < min(len(compound.fat), compound.n_sectors) and sector not in seen,
                "Invalid CFB Definition sector chain")
        seen.add(sector)
        chain.append(sector)
        sector = compound.fat[sector]
    require(sector == ENDOFCHAIN, "Unexpected CFB Definition sector padding")
    result = bytearray(compound.data)
    remaining = memoryview(replacement)
    while remaining:
        index, within = divmod(offset, sector_size)
        length = min(len(remaining), sector_size - within)
        raw = (chain[index] + 1) * sector_size + within
        result[raw:raw + length] = remaining[:length]
        remaining = remaining[length:]
        offset += length
    return bytes(result)


def set_marker_radius(source, target, radius_mm):
    source, target = Path(source), Path(target)
    require(target.suffix.casefold() == ".sldblk" and source.resolve() != target.resolve(),
            "Expected a new .SLDBLK output")
    compound = open_block(source)
    layout, offsets, coordinates = inspect(compound)
    require(layout.notes_present and len(layout.lines) == 3 and len(layout.circles) == 1,
            "This writer expects the triangular elevation marker with a full circle")
    ends = {(line.start, line.end) for line in layout.lines}
    circle, = layout.circles
    triangle = {index for line in ends for index in line}
    require(len(triangle) == 3 and {start for start, _ in ends} == {end for _, end in ends}
            and triangle.isdisjoint((circle.center, circle.radial_point)),
            "The triangle and circle must have separate control points")
    center = coordinates[circle.center]
    point = coordinates[circle.radial_point]
    limit = min(min(center[axis] - min(coordinates[i][axis] for i in triangle),
                    max(coordinates[i][axis] for i in triangle) - center[axis]) for axis in (0, 1))
    require(isfinite(radius_mm) and 0 < radius_mm < limit * 1000
            and circle.radius_mm < limit * 1000,
            "The original and edited circle must stay inside the triangle's overall bounds")
    old_pair = pack("<2d", *point)
    original = compound.streams()
    require(sum(stream.count(old_pair) for stream in original.values()) == 1
            and original[DEFINITION][offsets[circle.radial_point]:offsets[circle.radial_point] + 16] == old_pair,
            "Expected one persisted radial point")
    factor = radius_mm / circle.radius_mm
    new_pair = pack("<2d", *(origin + (radial - origin) * factor
                             for origin, radial in zip(center, point, strict=True)))
    require(new_pair != old_pair, "The circle radius is unchanged")
    output = replace_definition_range(compound, offsets[circle.radial_point], new_pair)
    saved = CompoundFile(output)
    edited, _, _ = inspect(saved)
    expected = {**original, DEFINITION: original[DEFINITION].replace(old_pair, new_pair, 1)}
    require(saved.streams() == expected and abs(edited.circles[0].radius_mm - radius_mm) < 1e-7,
            "The edited circle or preservation check failed")
    with target.open("xb") as destination:
        destination.write(output)
    return edited


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--radius-mm", type=float)
    args = parser.parse_args()
    if args.output is None and args.radius_mm is None:
        result = read(args.source)
    elif args.output is not None and args.radius_mm is not None:
        result = set_marker_radius(args.source, args.output, args.radius_mm)
    else:
        parser.error("--output and --radius-mm must be used together")
    print(json.dumps(asdict(result), indent=2))


if __name__ == "__main__":
    main()
