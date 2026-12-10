"""Generate typed sketch records for the observed rectangular blind-boss family."""

from argparse import ArgumentParser
from math import dist
from pathlib import Path
from runpy import run_path
from struct import pack_into, unpack_from


HERE = Path(__file__).resolve().parent
BOX = run_path(str(HERE / "generate-box.py"))
RF = run_path(str(HERE.parent / "resolved" / "encode-resolved.py"))
API = RF["API"]
ARCHIVE_CONTROLS = run_path(str(HERE.parent.parent / "cadmpeg-native-probe" / "envelope-stream-controls.py"))
DECL, WIDE, le = RF["DECL"], RF["WIDE"], RF["le"]
RESOLVED, PARTITION, KEYWORDS = RF["RESOLVED"], RF["PARTITION"], RF["KEYWORDS"]


def head(kind, locus, *, state=0, selector=4):
    fields = RF["PREVIOUS"]["record_head"](kind, locus, state)
    return fields[:37] + le("H", selector) + fields[39:]


def line_handle(slot, *, first=False):
    tag = DECL("sgLineHandle") if first else le("H", 0x80ba)
    return tag + RF["PREVIOUS"]["handle"](slot)


def profile_points(width, height):
    corners = (
        (3, (0.0, 0.0), (1, 2), 2),
        (0, (width, height), (3, 4), 4),
        (1, (0.0, height), (2, 3), 3),
        (1, (width, 0.0), (1, 4), 0xffffffff),
    )
    points = bytearray()
    for index, (kind, at, slots, next_id) in enumerate(corners):
        points.extend(head(kind, (4, 2)))
        points.extend(le("H2d2H", 0x1e, *at, 0, 2))
        points.extend(line_handle(slots[0], first=index == 0) + line_handle(slots[1]) + le("H", 0))
        points.extend(le("i", -2) + bytes(36) + le("IHI", 0, 0, next_id))
    helpers = ((-0.14261734171662524, 0.10256563825120632, 0, 0xffffffff), (width, 0.0, 1, 5))
    for x, y, next_array, next_id in helpers:
        points.extend(head(0, (5, 1), selector=5) + le("H2d2H", 0x1e, x, y, 0, 0))
        points.extend(bytes(6) + le("i", -2) + bytes(36) + le("IHI", next_array, 0, next_id))
    return bytes(points)


def profile_lines():
    # Selector 5 assigns a construction line to the helper points. The other four bound the rectangle.
    segments = ((0, 1, 1, 1), (0, 3, 4, 2), (0, 2, 3, 3), (2, 1, 2, 4), (3, 1, 0, 0))
    result = bytearray()
    for index, (first, second, following, identifier) in enumerate(segments):
        if index == 0:
            result.extend(head(0, (5, 1), selector=5))
        else:
            result.extend(head(1, (4, 2), state=1))
        result.extend(le("2HId2H2I", first, second, int(index > 0), -1.0, 0, 0, following, identifier))
    return bytes(result)


def parameter(name, measured, object_id):
    return (le("H", 0x8004) + WIDE(name) + le("IHBBII", 0, 0, 0, 0x40, 0xffffffff, 0) + WIDE("")
            + le("HdBHI", 0, measured, 0, 0, object_id) + bytes(16))


def dimensions(width, height):
    records = bytearray(bytes(36) + le("H", 4))
    instances = (("D1", height, 27, 2, 1), ("D2", width, 28, 3, 1),
                 ("D1", height, 29, 2, 0), ("D2", width, 30, 3, 0))
    for index, (name, value, identity, point, flags) in enumerate(instances):
        dimension = DECL("sgPntPntDist") if index == 0 else le("H", 0x80cd)
        length = DECL("moLengthParameter_c") if index == 0 else le("H", 0x80cf)
        records.extend(dimension + le("I", 0) + length + parameter(name, value, identity))
        records.extend(le("IHIH", 1, 2, flags, 0) + RF["point_handle"](0) + RF["point_handle"](point))
        records.extend(le("3H", 1, 1, 1) + bytes(28))
    return bytes(records)


def profile_region():
    region = DECL("moSketchRegion_c") + le("2H", 0x8052, 4)
    handles = b"".join(line_handle(index) for index in (2, 1, 4, 3))
    chain = (DECL("moSketchChain_c") + le("H4IHI6i", 4, 1, 2, 3, 4, 1, 0, 6, -1, 0, 0, 5, 5)
             + WIDE("") + le("Hi", 0, -1) + bytes(20))
    profile = le("IBIHII3H", 3, 1, 0, 0, 0, 100000, 0, 0, 0x80b3)
    return region + handles + bytes(30) + le("2I", 1, 1) + chain + profile


def encode_records(width_mm, height_mm):
    """Generate material sketch records without a native file or retained record bytes."""
    width, height = width_mm / 1000, height_mm / 1000
    return {
        "rectangle corner and helper points": (6040, 6988, profile_points(width, height)),
        "line geometry and sketch dimension objects": (7449, 8550, profile_lines() + dimensions(width, height)),
        "rectangle region and contour chain": (12012, 12248, profile_region()),
    }


def write_dimensions_probe(source, output, width_mm, height_mm, depth_mm, xt):
    history = bytearray(source.streams[RESOLVED].expanded)
    RF["qualify"](history, encode_records(20.0, 10.0))
    if len(history) != 15356 or history[:6] != le("IH", 110, 19):
        raise ValueError("The archive uses a different rectangle feature object map")
    width, height, depth = (value / 1000 for value in (width_mm, height_mm, depth_mm))
    replacements = encode_records(width_mm, height_mm)
    for start, end, data in replacements.values():
        history[start:end] = data
    # Parameter-linked sketch displays, boss parameter and its two reference points.
    for initial, value, offsets in (
            (0.02, width, (11198, 11222, 11368, 11392, 14225, 14249)), (-0.02, -width, (14422,)),
            (0.01, height, (9749, 9773, 9911, 9935, 14233, 14257)), (-0.01, -height, (14438,)),
            (0.01, depth, (14194, 14265, 14753, 14777)), (-0.01, -depth, (14591, 14615))):
        for offset in offsets:
            if unpack_from("<d", history, offset)[0] != initial:
                raise ValueError(f"Unrecognized dimension cache at expanded offset {offset}")
            pack_into("<d", history, offset, value)
    old_box = unpack_from("<4d", history, 13248)
    if old_box != (0.01, 0.005, 0.005, 0.024494897427831782):
        raise ValueError("Unrecognized boss selection box")
    pack_into("<4d", history, 13248, width / 2, height / 2, depth / 2, dist((0, 0, 0), (width, height, depth)))

    neutral = BOX["generate"](xt, width_mm, height_mm, depth_mm)
    carrier = API["parse_archive"](BOX["CYLINDER"]["geometry_carrier"](neutral))
    keywords = source.streams[KEYWORDS].expanded
    for old, new in (
            (b'<Dimension Name="D2">20</Dimension>', f'<Dimension Name="D2">{width_mm:g}</Dimension>'),
            (b'<Dimension Name="D1">10</Dimension></Sketch>', f'<Dimension Name="D1">{height_mm:g}</Dimension></Sketch>'),
            (b'<Dimension Name="D1">10</Dimension></Extrusion>', f'<Dimension Name="D1">{depth_mm:g}</Dimension></Extrusion>')):
        if keywords.count(old) != 1:
            raise ValueError("Unrecognized rectangle keyword record")
        keywords = keywords.replace(old, new.encode("ascii"))
    names = source.streams.keys()
    compact = API["parse_archive"](bytes(ARCHIVE_CONTROLS["build_control"](source, names)))
    ARCHIVE_CONTROLS["verify_control"](source, compact, names)
    # The old post-directory cache anchors refer to physical offsets in the witness.
    if compact.data[compact.footer + 20:compact.footer + 22] != b"\0\0":
        raise ValueError("Expected an uncommented end-of-directory record")
    compact = API["parse_archive"](compact.data[:compact.footer + 22])
    RF["PREVIOUS"]["save_control"](API, compact, output, {
        RESOLVED: bytes(history), PARTITION: carrier.streams[PARTITION].expanded, KEYWORDS: keywords,
    })


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("native_rectangle", type=Path)
    parser.add_argument("native_reverse", type=Path)
    parser.add_argument("xt", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--width-mm", type=float, default=23.75)
    parser.add_argument("--height-mm", type=float, default=10.0)
    parser.add_argument("--depth-mm", type=float, default=10.0)
    args = parser.parse_args()
    reverse = API["read_archive"](args.native_reverse)
    records = encode_records(20.0, 10.0)
    RF["qualify"](reverse.streams[RESOLVED].expanded, records)
    xt = BOX["GRAPH"]["load_xt"](args.xt)
    write_dimensions_probe(API["read_archive"](args.native_rectangle), args.output,
                           args.width_mm, args.height_mm, args.depth_mm, xt)
    print(f"Generated {sum(len(data) for _, _, data in records.values())} typed sketch-history bytes")


if __name__ == "__main__":
    main()
