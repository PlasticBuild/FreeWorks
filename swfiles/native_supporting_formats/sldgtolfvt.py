"""Read and preserve the measured legacy composite positional tolerance favorite."""

from argparse import ArgumentParser
from dataclasses import asdict, dataclass, replace
import json
from pathlib import Path
import re
from struct import pack, unpack_from


CLASS = pack("<HHH", 0xffff, 1, 16) + b"moGTolFavorite_c"
WIDE = b"\xff\xfe\xff"
POSITION = "<IGTOL-POSI>"
MMC = "<MOD-MMC>"
NUMBER = re.compile(r"\.[0-9]{3}")
MAX_FILE_BYTES = 16 * 1024 * 1024


@dataclass(frozen=True)
class Datum:
    text: str
    material_condition: str


@dataclass(frozen=True)
class Frame:
    symbol: str
    tolerance: str
    material_condition: str
    datums: tuple[Datum, ...]


@dataclass(frozen=True)
class Favorite:
    name: str
    version: int
    preview_dimensions: tuple[int, int]
    frames: tuple[Frame, ...]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def wide(text):
    return WIDE + bytes((len(text),)) + text.encode("utf-16-le")


def read_string(data, at):
    require(0 <= at <= len(data) - 4 and data[at:at + 3] == WIDE, "Expected a native short UTF-16 field")
    length = data[at + 3]
    end = at + 4 + 2 * length
    require(end <= len(data), "Native string extends past the favorite")
    return data[at + 4:end].decode("utf-16-le"), end


def positive_tolerance(value):
    return bool(NUMBER.fullmatch(value) and value != ".000")


def read_frames(data, at):
    frames = []
    tolerance_offsets = []
    for _ in range(2):
        symbol, at = read_string(data, at)
        require(symbol == POSITION and data[at:at + 1] == b"\x01", "Unexpected position frame header")
        at += 1
        tolerance_offsets.append(at + 4)
        tolerance, at = read_string(data, at)
        modifier, at = read_string(data, at)
        require(positive_tolerance(tolerance) and modifier == MMC and data[at:at + 1] == b"\0",
                "Expected one positive three-digit tolerance with an MMC modifier")
        at += 1
        datums = []
        for _ in range(3):
            datum, at = read_string(data, at)
            modifier, at = read_string(data, at)
            datums.append(Datum(datum, modifier))
        tail = wide("") * 2
        require(data[at:at + len(tail)] == tail, "Unexpected legacy datum continuation")
        at += len(tail)
        frames.append(Frame(symbol, tolerance, MMC, tuple(datums)))
    require(tuple(frame.datums for frame in frames) == (
        (Datum("A B", ""), Datum("N", MMC), Datum("P", "")),
        (Datum("A B", ""), Datum("", ""), Datum("", "")),
    ), "Expected the observed two-level datum layout")
    require(data[at:at + 8] == pack("<II", 1, 2), "Unexpected trailer after both geometric tolerance frames")
    return tuple(frames), tuple(tolerance_offsets)


def inspect(data):
    require(64 <= len(data) <= MAX_FILE_BYTES, "Invalid favorite file size")
    version, image_size = unpack_from("<II", data)
    header_len, width, height, planes, bits, compression, compressed_size = unpack_from("<IiiHHII", data, 8)
    require(version == 2669 and header_len == 40 and 1 <= width <= 4096 and 1 <= height <= 4096
            and (planes, bits, compression) == (1, 8, 1) and compressed_size > 0
            and image_size == header_len + 256 * 4 + compressed_size,
            "Expected the legacy favorite's RLE8 bitmap preview")
    body = 8 + image_size
    require(data[body:body + len(CLASS)] == CLASS and data.count(CLASS) == 1,
            "Expected one native moGTolFavorite_c object after the bitmap")
    name = "composite position"
    require(data.endswith(wide(name) + b"\xcd" * 4), "Unrecognized favorite name or end marker")
    frame = data.find(wide(POSITION), body + len(CLASS))
    require(frame >= body + len(CLASS) + 4 and data[frame - 4:frame] == pack("<I", 2)
            and data.count(wide(POSITION)) == 2,
            "Expected two identifiable positional tolerance rows")
    frames, offsets = read_frames(data, frame)
    return Favorite(name, version, (width, height), frames), offsets


def load(path):
    path = Path(path)
    require(path.suffix.casefold() == ".sldgtolfvt" and path.stat().st_size <= MAX_FILE_BYTES,
            "Expected a native .SLDGTOLFVT")
    return path.read_bytes()


def read(path):
    return inspect(load(path))[0]


def set_tolerance(source, target, frame, value):
    source, target = Path(source), Path(target)
    require(target.suffix.casefold() == ".sldgtolfvt" and source.resolve() != target.resolve(),
            "Save the edit to a new .SLDGTOLFVT filename")
    require(frame in (1, 2) and positive_tolerance(value), "Use frame 1 or 2 and a positive value like .018")
    data = load(source)
    favorite, offsets = inspect(data)
    index = frame - 1
    original = favorite.frames[index].tolerance
    require(value != original, "The tolerance is unchanged")
    at = offsets[index]
    expected = original.encode("utf-16-le")
    expected_count = sum(field.tolerance == original for field in favorite.frames)
    require(data[at:at + 8] == expected and data.count(wide(original)) == expected_count,
            "The tolerance value also appears outside the parsed native frames")
    result = data[:at] + value.encode("utf-16-le") + data[at + 8:]
    edited, _ = inspect(result)
    frames = list(favorite.frames)
    frames[index] = replace(frames[index], tolerance=value)
    require(edited == replace(favorite, frames=tuple(frames)), "Unexpected change to the native favorite")
    with target.open("xb") as output:
        output.write(result)
    return edited


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--frame", type=int, choices=(1, 2))
    parser.add_argument("--tolerance")
    args = parser.parse_args()
    if args.output is None and args.frame is None and args.tolerance is None:
        result = read(args.source)
    elif args.output is not None and args.frame is not None and args.tolerance is not None:
        result = set_tolerance(args.source, args.output, args.frame, args.tolerance)
    else:
        parser.error("--output, --frame, and --tolerance must be used together")
    print(json.dumps(asdict(result), indent=2))


if __name__ == "__main__":
    main()
