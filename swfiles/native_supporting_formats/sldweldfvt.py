"""Read and edit the observed legacy symmetric double-sided fillet favorite."""

from argparse import ArgumentParser
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path
import re
from struct import pack, unpack_from


TAG = b"moWeldFavorite_c"
CLASS = pack("<HHH", 0xffff, 1, len(TAG)) + TAG
UTF16 = b"\xff\xfe\xff"
BODY_SHA = "60d45e205aaa68bcbcc923c12acf3a47db617acb50b5b6c589dbe131c7947524"
NAME_SUFFIX = " fillet both side"


@dataclass(frozen=True)
class Favorite:
    name: str
    size_text: str
    style: str = "Double-sided fillet"


def need(condition, description):
    if not condition:
        raise ValueError(description)


def wide(text):
    return UTF16 + bytes([len(text)]) + text.encode("utf-16-le")


def valid_size(value):
    return bool(re.fullmatch(r"\.[0-9]{2}", value) and value != ".00")


def inspect(data):
    need(64 <= len(data) <= 4 * 1024 * 1024, "Invalid weld favorite file size")
    version, preview_bytes = unpack_from("<II", data)
    dib_header = unpack_from("<IiiHHII", data, 8)
    need(version == 2666 and dib_header[:6] == (40, 948, 684, 1, 8, 1)
         and preview_bytes == dib_header[-1] + 1064, "Expected the measured legacy weld favorite preview")
    body_at = 8 + preview_bytes
    body = data[body_at:]
    need(body.startswith(CLASS) and len(body) == 3300, "Expected the legacy moWeldFavorite_c fillet layout")
    offsets = (6 + 1961, 6 + 2021, len(body) - 44)
    sizes = tuple(body[at:at + 6].decode("utf-16-le") for at in offsets)
    size = sizes[0]
    need(valid_size(size) and all(other == size for other in sizes),
         "Expected two equal weld sizes and the matching embedded favorite name")
    name = "0" + size + NAME_SUFFIX
    need(body.count(wide("<AWLD-FILL>")) == 2 and body.endswith(wide(name) + b"\xcd" * 4),
         "Expected the stock ANSI double-sided fillet with no additional text")
    normalized = bytearray(body)
    for at in offsets:
        normalized[at:at + 6] = bytes(6)
    need(sha256(normalized).hexdigest() == BODY_SHA, "The weld favorite settings differ from the observed sample")
    return Favorite(name, size), tuple(body_at + at for at in offsets)


def load(path):
    path = Path(path)
    need(path.suffix.casefold() == ".sldweldfvt" and path.stat().st_size <= 4 * 1024 * 1024,
         "Expected a native .SLDWELDFVT")
    return path.read_bytes()


def read(path):
    return inspect(load(path))[0]


def write_size(source, target, value):
    source, target = Path(source), Path(target)
    need(target.suffix.casefold() == ".sldweldfvt" and target.resolve() != source.resolve(),
         "Save the edited weld favorite under a new .SLDWELDFVT filename")
    need(valid_size(value), "Use a positive two-decimal fillet size such as .38")
    data = load(source)
    favorite, offsets = inspect(data)
    need(value != favorite.size_text, "The weld size is unchanged")
    result = bytearray(data)
    encoding = value.encode("utf-16-le")
    for at in offsets:
        result[at:at + 6] = encoding
    edited, _ = inspect(result)
    need(edited == replace(favorite, name="0" + value + NAME_SUFFIX, size_text=value),
         "The native weld favorite did not reopen with the requested dimensions")
    with target.open("xb") as destination:
        destination.write(result)
    return edited


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--size")
    args = parser.parse_args()
    if args.output is None and args.size is None:
        result = read(args.source)
    elif args.output is not None and args.size is not None:
        result = write_size(args.source, args.output, args.size)
    else:
        parser.error("--output and --size must be used together")
    print(result)


if __name__ == "__main__":
    main()
