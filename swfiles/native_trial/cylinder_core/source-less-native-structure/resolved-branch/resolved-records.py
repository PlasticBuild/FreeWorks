"""Build typed ResolvedFeatures records for the verified centered-circle part."""

from argparse import ArgumentParser
from hashlib import sha256
from math import cos, isclose, radians, sin
from pathlib import Path
from runpy import run_path
from struct import pack, pack_into, unpack_from


BRANCH = Path(__file__).resolve().parent
WORK = BRANCH.parent.parent
RESOLVED = "Contents/Config-0-ResolvedFeatures"
PARTITION = "Contents/Config-0-Partition"
KEYWORDS = "swXmlContents/KeyWords"
ARC_CLASS = 0x80ba
NODE_NAME_CLASS = 0x8004
LIST_CLASS = 0x8052
LENGTH_PARAMETER_CLASS = 0x80c8
RADIUS_PARAMETER_ID = 27
DEPTH_PARAMETER_ID = 28
NATIVE_RADIUS = 7.85
NATIVE_DEPTH = 23.65
STD_SECTION_HEADER = pack("<IH", 110, 19)


def declaration(name):
    raw = name.encode("ascii")
    return pack("<3H", 0xffff, 1, len(raw)) + raw


def wide(value):
    data = value.encode("utf-16le")
    return bytes((0xff, 0xfe, 0xff, len(data) // 2)) + data


def record_head(kind, locus, state):
    attributes = pack("<HHBiHHf", 0xffff, 31, 3, -1, 0xffff, 0xffff, -1.0)
    return (attributes + pack("<I5HfHH", kind, 0, *locus, 1, state, -1.0, 0, 4)
            + bytes(9) + pack("<d", 1.0) + bytes(8))


def point_record(*, kind, locus, point, role, uses, handles, next_array, next_id):
    return (record_head(kind, locus, 0) + pack("<H2d2H", 0x1e, *point, role, uses)
            + handles + pack("<i", -2) + bytes(36) + pack("<IHI", next_array, 0, next_id))


def handle(slot=0):
    return pack("<Hii", slot, -1, 0)


def parameter(value, object_id):
    named_head = (pack("<H", NODE_NAME_CLASS) + wide("D1")
                  + pack("<IHBBII", 0, 0, 0, 0x40, 0xffffffff, 0) + wide(""))
    return named_head + pack("<HdBHI", 0, value, 0, 0, object_id) + bytes(16)


def radial_dimension(radius_m):
    relation = pack("<IHIH", 3, 2, 0, 0)
    operands = (pack("<H", ARC_CLASS) + handle() + declaration("sgEntHandle")
                + pack("<HiiH", 0x777f, -2, -1, 0))
    tail = bytes(10) + pack("<d", 1.0) + bytes(16)
    return (declaration("sgCircleDim") + pack("<I", 0) + declaration("moLengthParameter_c")
            + parameter(radius_m, RADIUS_PARAMETER_ID) + relation + operands + tail)


def sketch_region():
    boundary = pack("<3H", LIST_CLASS, 1, ARC_CLASS) + handle()
    records = pack("<II", 1, 1)
    chain = (declaration("moSketchChain_c") + pack("<HIHIiiiiii", 1, 1, 1, 0, 6, -1, 0, 0, 5, 5)
             + wide("") + pack("<Hi", 0, -1) + bytes(20))
    # The one-contour profile derives from these sketch entities. Flag 1 means no cached body.
    profile = pack("<IBIHII3H", 3, 1, 0, 0, 0, 100000, 0, 0, 0x80b3)
    return declaration("moSketchRegion_c") + boundary + bytes(30) + records + chain + profile


def build_pieces(radius_mm, depth_mm):
    radius = radius_mm / 1000
    angle = radians(17)
    center = point_record(kind=1, locus=(4, 2), point=(0.0, 0.0), role=0, uses=1,
                          handles=pack("<3H", 0, 0, 1), next_array=0, next_id=1)
    rim = point_record(kind=0, locus=(5, 1), point=(radius * cos(angle), radius * sin(angle)),
                       role=2, uses=2, handles=declaration("sgArcHandle") + handle() + bytes(4),
                       next_array=1, next_id=3)
    circle = (record_head(1, (4, 2), 1) + pack("<HHIdiH4iHII", 1, 1, 1, -1.0, 1, 0,
                                              -2, -2, -2, -2, 0, 0, 0))
    blind = declaration("moEndSpec_c") + pack("<HIIIHII", 0, 1, 0, 0, 0, 0, 0)
    end = pack("<H", LENGTH_PARAMETER_CLASS) + parameter(depth_mm / 1000, DEPTH_PARAMETER_ID)
    return {
        "center and rim points": (6052, 6361, center + rim),
        "full circle": (6842, 6954, circle),
        "driving-radius dimension": (6978, 7174, radial_dimension(radius)),
        "sketch region, chain and profile tail": (9070, 9258, sketch_region()),
        "blind extrusion end": (10696, 10737, blind),
        "extrusion-depth parameter": (11490, 11555, end),
    }


def verify_reference(body, radius_mm, depth_mm):
    """Qualify section offsets and typed bytes against the expected native history."""
    if body[:6] != STD_SECTION_HEADER or len(body) != 12694:
        raise ValueError("The native part does not have the expected shared MFC map and length")
    for name, (start, end, generated) in build_pieces(radius_mm, depth_mm).items():
        old = body[start:end]
        if len(old) != len(generated):
            raise ValueError(f"{name} has {len(generated)} bytes, expected {len(old)}")
        if name == "center and rim points":
            coordinate = 6260 - start
            old_point = unpack_from("<2d", old, coordinate)
            point = unpack_from("<2d", generated, coordinate)
            if not all(isclose(x, y, rel_tol=1e-13) for x, y in zip(old_point, point)):
                raise ValueError(f"Unexpected native circle rim {old_point}")
            old = old[:coordinate] + generated[coordinate:coordinate + 16] + old[coordinate + 16:]
        if old != generated:
            offset = next(i for i, (old_byte, new_byte) in enumerate(zip(old, generated))
                          if old_byte != new_byte)
            raise ValueError(f"{name} mismatch at {start + offset}, old {old[offset]}, new {generated[offset]}")


def write_history(source, radius, depth):
    verify_reference(source, NATIVE_RADIUS, NATIVE_DEPTH)
    result = bytearray(source)
    # Display and topology-reference fields outside the independently generated records.
    for fields, old_value, new_value in (
            ((8092, 8326, 8350, 11555, 11579), NATIVE_RADIUS, radius),
            ((11752,), -NATIVE_RADIUS, -radius),
            ((11595, 12083, 12107), NATIVE_DEPTH, depth)):
        for offset in fields:
            old, = unpack_from("<d", result, offset)
            if not isclose(old, old_value / 1000, rel_tol=1e-13):
                raise ValueError(f"Unexpected native cache at {offset}")
            pack_into("<d", result, offset, new_value / 1000)
    for start, end, data in build_pieces(radius, depth).values():
        result[start:end] = data
    return bytes(result)


def keywords(payload, radius, depth):
    for old, new in ((b">R0.31</", f">R{radius / 25.4:.2f}</".encode("ascii")),
                     (b">0.93</", f">{depth / 25.4:.2f}</".encode("ascii"))):
        if payload.count(old) != 1:
            raise ValueError(f"Unexpected initial searchable dimension {old!r}")
        payload = payload.replace(old, new)
    return payload


def save_control(api, source, output, updates):
    candidate = api["parse_archive"](api["rewrite_archive"](source, updates, relocate=True))
    if tuple(candidate.streams) != tuple(source.streams):
        raise ValueError("Part archive membership changed")
    for name, stream in candidate.streams.items():
        prior = source.streams[name]
        if name in updates:
            if stream.expanded != updates[name] or stream.expanded == prior.expanded:
                raise ValueError(f"Replacement did not cause the expected payload change: {name}")
        elif candidate.data[stream.local:stream.end] != source.data[prior.local:prior.end]:
            raise ValueError(f"Unrelated data changed: {name}")
    with output.open("xb") as destination:
        destination.write(candidate.data)
    print(f"{output.name}: {sha256(candidate.data).hexdigest()}")


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("alternate_native", type=Path)
    parser.add_argument("xt_schema", type=Path)
    parser.add_argument("output", nargs="?", default=BRANCH, type=Path)
    args = parser.parse_args()
    api = run_path(str(WORK / "standalone-feature-writer.py"))
    original = api["read_archive"](args.baseline)
    source_history = original.streams[RESOLVED].expanded
    alternate = api["read_archive"](args.alternate_native)
    verify_reference(alternate.streams[RESOLVED].expanded, 12.0, 15.0)
    matched = write_history(source_history, NATIVE_RADIUS, NATIVE_DEPTH)
    save_control(api, original, args.output / "01-generated-resolved-cylinder-records.SLDPRT",
                 {RESOLVED: matched})

    generator = run_path(str(WORK / "generate-parasolid-13006-cylinder.py"))
    xt = generator["GRAPH"]["load_xt"](args.xt_schema)
    radius, depth = 8.125, 24.375
    partition = generator["generate"](xt, radius, depth)
    geometry = api["parse_archive"](generator["geometry_carrier"](partition)).streams[PARTITION].expanded
    new_dimensions = {
        RESOLVED: write_history(source_history, radius, depth),
        PARTITION: geometry,
        KEYWORDS: keywords(original.streams[KEYWORDS].expanded, radius, depth),
    }
    save_control(api, original, args.output / "02-generated-resolved-new-cylinder-dimensions.SLDPRT",
                 new_dimensions)
    print(f"Generated {sum(len(data) for _, _, data in build_pieces(radius, depth).values())} typed history bytes")


if __name__ == "__main__":
    main()
