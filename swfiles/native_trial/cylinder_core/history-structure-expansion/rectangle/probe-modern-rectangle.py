"""Test a modern rectangle with eleven generated streams and a guarded editable history."""

from argparse import ArgumentParser
from dataclasses import replace
from pathlib import Path
from runpy import run_path
from struct import pack_into, unpack_from


HERE = Path(__file__).resolve().parent
LEGACY = run_path(str(HERE / "encode-rectangle-history.py"))
MODERN = run_path(str(HERE / "assemble-modern-part.py"))
RF, API = LEGACY["RF"], LEGACY["API"]
RESOLVED, DECL, WIDE, le = RF["RESOLVED"], RF["DECL"], RF["WIDE"], RF["le"]
BINDING = RF["Binding"]("", "Part1", boss_id=34, plane_reference_id=103)


def corners(width, height):
    records = bytearray(LEGACY["profile_points"](width, height)[:664])
    pack_into("<I", records, 336, 3)
    pack_into("<I", records, 498, 4)
    return records[:-10] + le("IHI", 1, 0, 5)


def dimensions(width, height):
    data = bytearray(bytes(36) + le("H", 2))
    roles = (("sgPntPntVertDist", "D1", height, 27, 2), ("sgPntPntHorDist", "D2", width, 28, 3))
    for index, (kind, name, length, object_id, operand) in enumerate(roles):
        quantity = DECL("moLengthParameter_c") if index == 0 else le("H", 0x80cf)
        parameter = LEGACY["parameter"](name, length, object_id)
        data.extend(DECL(kind) + bytes(4) + quantity + parameter)
        data.extend(le("IHIH", 1, 2, 0, 0) + RF["point_handle"](0) + RF["point_handle"](operand))
        data.extend(le("3H", 1, 1, 1) + bytes(28))
    return bytes(data)


def line_relation(form, slot):
    return bytes(8) + le("i", -1) + bytes(16) + le("IIHI", form, 2, 0, 0xfffe) + LEGACY["line_handle"](slot)


def relations():
    horizontal_vertical = b"".join(line_relation(form, slot) for form, slot in ((5, 2), (4, 1), (5, 4), (4, 3)))
    origin = (bytes(8) + le("i", -1) + bytes(16) + le("IIHI", 9, 2, 0, 0xfffe)
              + RF["point_handle"](4) + RF["point_handle"](0) + bytes(8) + le("2i", -1, -1) + bytes(24))
    return le("3H", 0, 0, 4) + horizontal_vertical + le("H", 1) + origin + bytes(12) + le("2H", 0x8052, 2)


def profile_head():
    sketch = RF["STABLE_SKETCH"]
    native_stamp = replace(sketch, revision=118, filetime_high=0x01dd7f23,
                           filetime_low=0xcaebb80d, cached_value=0.0)
    head = RF["user_sketch_head"](BINDING, native_stamp)
    return head[:-16] + le("HI3HI", 0x80ad, 5, 0, 0, 0, 1)


def projection(reference_id):
    body = RF["projected_origin"](replace(BINDING, origin_projection_id=reference_id))[:-16]
    return body[:-10] + le("IHII", 5, 0, 0, 0xffffffff)


def modern_records(width, height, reference_id):
    return {
        "sketch feature header": (5835, 6052, profile_head()),
        "corner geometry": (6052, 6716, corners(width, height)),
        "origin projection": (6716, 7185, projection(reference_id)),
        "modeling lines and two size dimensions": (7185, 8027, LEGACY["profile_lines"]() + dimensions(width, height)),
        "horizontal, vertical and origin-coincident relations": (8027, 8373, relations()),
        "closed region and its contour": (11505, 11741, LEGACY["profile_region"]()),
        "front plane support": (11741, 11904, RF["front_plane"](BINDING)),
    }


def change_scalars(history, width, height, depth):
    for old, new, positions in (
            (0.02, width, (10687, 10711, 10857, 10881, 13942, 13966)), (-0.02, -width, (14139,)),
            (0.01, height, (9230, 9254, 9392, 9416, 13950, 13974)), (-0.01, -height, (14155,)),
            (0.01, depth, (13911, 13982, 14470, 14494)), (-0.01, -depth, (14308, 14332))):
        for offset in positions:
            if unpack_from("<d", history, offset)[0] != old:
                raise ValueError(f"Unexpected original dimensional binding at {offset}")
            pack_into("<d", history, offset, new)


def rebind_owner(history, title):
    start = 12315
    first = WIDE("") + le("H", 0x8103) + WIDE("Part1")
    if history[start:start + len(first)] != first:
        raise ValueError("Expected the native empty-path, first-save producer record")
    return bytes(history[:start] + WIDE(f"{title}.SLDPRT") + le("H", 0x8103) + WIDE(title)
                 + history[start + len(first):])


def write(width, height, depth, schema, output, reference):
    """Export the measured corner rectangle family from the qualified first-save reference."""
    source = API["read_archive"](Path(reference))
    output = Path(output)
    history = bytearray(source.streams[RESOLVED].expanded)
    if len(history) != 15081 or history[:6] != le("IH", 110, 19):
        raise ValueError("Expected the accepted first-save 17000 rectangle layout")
    reference_id, = unpack_from("<I", history, 6935)
    RF["qualify"](history, modern_records(0.02, 0.01, reference_id))
    records = modern_records(width / 1000, height / 1000, reference_id)
    for start, end, data in records.values():
        history[start:end] = data
    change_scalars(history, width / 1000, height / 1000, depth / 1000)
    history = rebind_owner(history, output.stem)
    streams = MODERN["assemble"](output.stem, width, height, depth, Path(schema), history,
                                 boss_id=BINDING.boss_id, next_object_id=BINDING.boss_id + 1)
    MODERN["emit"](output, streams)
    print(f"Synthesized {sum(len(data) for _, _, data in records.values())} typed rectangle history bytes")


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("witness", type=Path)
    parser.add_argument("schema", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--width-mm", type=float, default=23.75)
    parser.add_argument("--height-mm", type=float, default=13.625)
    parser.add_argument("--depth-mm", type=float, default=17.4)
    args = parser.parse_args()
    write(args.width_mm, args.height_mm, args.depth_mm, args.schema, args.output, args.witness)


if __name__ == "__main__":
    main()
