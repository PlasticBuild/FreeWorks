"""Read and write the measured machining-required surface-finish favorite."""

from argparse import ArgumentParser
from base64 import b64decode
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from pathlib import Path
import re
from struct import pack, unpack_from
from zlib import decompress

if __package__:
    from . import surface_finish_preview
else:
    import surface_finish_preview


TAG = b"moSFFavorite_c"
CLASS = pack("<HHH", 0xffff, 1, len(TAG)) + TAG
WIDE = b"\xff\xfe\xff"
NUMBER = re.compile(r"[0-9]\.[0-9]")
BODY_SIZE = 3595
BODY_HASH = "d13fa2d798069b96c1f73a763ef912bba6c0c9689cd7748db0e92f63fbc08bd0"
ROUGHNESS_OFFSET = 1539
NAME_ROUGHNESS_OFFSET = BODY_SIZE - 10
PALETTE_OFFSET = 8 + 40
MAX_BYTES = 4 * 1024 * 1024
ROUGHNESS_ERROR = "Use a positive single-digit roughness with one decimal, such as 3.2"

# Normalized v3400 machining-required record, identical across both measured
# native witnesses. The bitmap, two roughness fields and ID are reconstructed.
_BODY = (
    "eNr7/5+RgY8hNz/YzS2xLL8osyQ1Prn7kF6X3A8P+x+Pur9VKObaL+NyUy1lqrL/s/LjJd+kADjN"
    "yMDAwIQFV4usc39YVWIPoVug+rPg5jDAwQd7GA1T+6sua0/J5Aq4Woh4CtguLOADVGEX3FBGJkaQ"
    "WmYQE7sehv///qNgsDYGiM0dcBdA6Ax7BiY+BgYBiGkwE9FNhoUEjIaEUII9AxZ1cL2zZoJApT2y"
    "ZkasfsPqEUgsRdgD9TCi62VE1gFxTIO9hq5LyG/Fl/ZQ2xiRFFkeYIKGGQsQf8x43LH1xxO77fF2"
    "kYYxb+0g/CN2yGrmN8ZnRj1Qs//A+62miNnAHsJns8fqU6h3RFCDv6BY1yLo4AUM3wHl+JwZUhny"
    "GEoYShmKGCoZFBjcGfKBvAyGTIZkhsqXaoYca3IwAheWLFGTFmaKGWjzMbPB0DIfV/igmzMaPuSF"
    "D3JZgJ6NmNDKCkYshQsuOfRiD4qZcReKGMUXUELAE+jxMoZEhhygZ1OAXncDeh0UFG5AsWRgsEC9"
    "sZ/c4IWUMf+BAO4peliL7n9GRmyFNzjwkQHIrVxQdu/brQu+H9tgB6OBRjAyQspZOoUcStDRMcZw"
    "JC2SMCwR4gWMuHRCNNMjiEny0CDIQXS0djRs8JXpYH/DAwBezhBBkq8T1rYEa4QVaXCTGOmTaQYk"
    "xAe6FTMEWqmswcDQRgAAA4Ql3g=="
)


@dataclass(frozen=True)
class Favorite:
    name: str
    maximum_roughness: str
    style: str
    version: int
    native_id: int
    preview_dimensions: tuple[int, int]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def wide(text):
    return WIDE + bytes([len(text)]) + text.encode("utf-16-le")


def text(data, offset):
    require(0 <= offset <= len(data) - 4 and data[offset:offset + 3] == WIDE,
            "Expected a native short UTF-16 field")
    limit = offset + 4 + 2 * data[offset + 3]
    require(limit <= len(data), "Favorite text extends past the file")
    return data[offset + 4:limit].decode("utf-16-le"), limit


def valid_roughness(value):
    return bool(NUMBER.fullmatch(value) and value != "0.0")


def inspect(data):
    require(64 <= len(data) <= MAX_BYTES, "Invalid favorite file size")
    version, preview_length = unpack_from("<II", data)
    header, width, height, planes, bits, compression, pixels = unpack_from("<IiiHHII", data, 8)
    require(version == 3400 and (header, width, height, planes, bits, compression) == (40, 940, 676, 1, 8, 1)
            and pixels > 0 and preview_length == header + 256 * 4 + pixels,
            "Expected the version-3400 favorite with a 940 × 676 RLE8 preview")
    body_start = 8 + preview_length
    body = data[body_start:]
    require(body.startswith(CLASS) and len(body) == BODY_SIZE, "Expected the measured moSFFavorite_c layout")
    field = body_start + ROUGHNESS_OFFSET - 4
    value, stop = text(data, field)
    empty = wide("")
    require(valid_roughness(value) and data[field - 5 * len(empty):field] == empty * 5
            and data[stop:stop + 4 * len(empty)] == empty * 4,
            "Expected minimum roughness as the only populated text slot")
    name_field = body_start + NAME_ROUGHNESS_OFFSET - 8
    name, footer = text(data, name_field)
    require(footer == len(data) - 4 and name == "SF" + value, "The embedded name does not match its roughness")
    identity, = unpack_from("<I", data, footer)
    require(identity in (1, 2), "Unsupported favorite identity")
    offsets = (field + 4, name_field + 8)
    shape = bytearray(body)
    # Both genuine witnesses have the same body after masking only the
    # editable digits, repeated name digits, and the distinct favorite IDs.
    for at in offsets:
        offset = at - body_start
        shape[offset:offset + 6] = bytes(6)
    shape[-4:] = bytes(4)
    require(sha256(shape).hexdigest() == BODY_HASH,
            "Unsupported machining symbol, style, or additional favorite settings")
    return Favorite(name, value, "Machining Required", version, identity, (width, height)), offsets


def load(path):
    path = Path(path)
    require(path.suffix.casefold() == ".sldsffvt" and path.stat().st_size <= MAX_BYTES,
            "Expected a bounded .SLDSFFVT file")
    return path.read_bytes()


def read(path):
    return inspect(load(path))[0]


def _preview_header(value):
    bitmap = surface_finish_preview.bitmap(value)
    return pack("<II", 3400, len(bitmap)) + bitmap


def _save(target, output, value, identity):
    favorite, _ = inspect(output)
    expected = Favorite("SF" + value, value, "Machining Required", 3400, identity,
                        (surface_finish_preview.WIDTH, surface_finish_preview.HEIGHT))
    require(favorite == expected, "Readback of the favorite differs from the requested roughness")
    created = False
    try:
        with target.open("xb") as destination:
            created = True
            destination.write(output)
    except OSError:
        if created:
            target.unlink(missing_ok=True)
        raise
    return favorite


def author_roughness(target, value):
    target = Path(target)
    require(target.suffix.casefold() == ".sldsffvt", "Save the favorite to a new .SLDSFFVT filename")
    require(valid_roughness(value), ROUGHNESS_ERROR)
    body = bytearray(decompress(b64decode(_BODY)))
    require(len(body) == BODY_SIZE and sha256(body).hexdigest() == BODY_HASH,
            "The bundled surface-finish record is corrupt")
    payload = value.encode("utf-16-le")
    for offset in (ROUGHNESS_OFFSET, NAME_ROUGHNESS_OFFSET):
        body[offset:offset + len(payload)] = payload
    body[-4:] = pack("<I", 1)
    return _save(target, _preview_header(value) + body, value, 1)


def write_roughness(source, target, value):
    source, target = Path(source), Path(target)
    require(target.suffix.casefold() == ".sldsffvt" and source.resolve() != target.resolve(),
            "Save the favorite to a new .SLDSFFVT filename")
    require(valid_roughness(value), ROUGHNESS_ERROR)
    data = load(source)
    favorite, offsets = inspect(data)
    require(value != favorite.maximum_roughness, "The roughness is unchanged")
    old = favorite.maximum_roughness.encode("utf-16-le")
    new = value.encode("utf-16-le")
    require(data.count(old) == len(offsets), "The roughness text also appears outside the two parsed fields")
    output = bytearray(data)
    for at in offsets:
        require(output[at:at + 6] == old, "The measured roughness field moved")
        output[at:at + 6] = new
    body_start = len(output) - BODY_SIZE
    if (data[PALETTE_OFFSET:PALETTE_OFFSET + len(surface_finish_preview.PALETTE)] == surface_finish_preview.PALETTE
            and data[:body_start] == _preview_header(favorite.maximum_roughness)):
        output = _preview_header(value) + output[body_start:]
    return _save(target, output, value, favorite.native_id)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, nargs="?")
    parser.add_argument("--create", action="store_true", help="Create a favorite without a source")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--roughness")
    args = parser.parse_args()
    if args.create and args.source is None and args.output is not None and args.roughness is not None:
        result = author_roughness(args.output, args.roughness)
    elif args.create or args.source is None:
        parser.error("Provide an input file, or use --create with --output and --roughness")
    elif args.output is None and args.roughness is None:
        result = read(args.source)
    elif args.output is not None and args.roughness is not None:
        result = write_roughness(args.source, args.output, args.roughness)
    else:
        parser.error("--output and --roughness must be used together")
    print(json.dumps(asdict(result), indent=2))


if __name__ == "__main__":
    main()
