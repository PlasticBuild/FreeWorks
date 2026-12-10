"""Write the supported Front Plane rectangular blind boss entirely from typed records."""

from argparse import ArgumentParser
from dataclasses import replace
from math import isfinite
from pathlib import Path
from runpy import run_path
from struct import pack_into


HERE = Path(__file__).resolve().parent
PROBE = run_path(str(HERE / "probe-modern-rectangle.py"))
DEFAULT = run_path(str(HERE.parent / "resolved-defaults" / "encode-defaults.py"))
BOSS = run_path(str(HERE / "encode-modern-boss.py"))
DISPLAY = run_path(str(HERE / "encode-modern-sketch-display.py"))
MODERN = PROBE["MODERN"]
ORIGIN_PROJECTION_ID = 117


def modeled_defaults(width, height, depth):
    """Serialize the shared classes and initialize rectangle-specific default view fields."""
    output = bytearray(DEFAULT["encode"](DEFAULT["Defaults"](boss_id=34)))
    for index, position in enumerate((92, 291, 493, 992, 1394, 2022, 2258, 2476, 3109, 4991)):
        revision = 107 + index if index < 8 else 116 + index - 8
        pack_into("<I", output, position, revision)
    regular = (177, 376, 578, 1077, 1479, 2107, 2343, 2561, 3194, 3399, 3918, 4488)
    helper = (1276, 1753, 1948, 2771)
    for low, offsets in ((0xcaeb42e8, regular), (0xc9293c9a, helper), (0xcaeb69f4, (5076,))):
        for position in offsets:
            pack_into("<2I", output, position, 0x01dd7f23, low)
    for position, time in ((767, 1795861958), (886, BOSS["FEATURE_TIME"])):
        pack_into("<I", output, position, time)

    cx, cy, cz = width / 2, height / 2, depth / 2
    ax, ay, az = cx + width / 20, cy + height / 20, cz + depth / 20
    xmin, ymax, zmin, zmax = cx - ax, cy + ay, cz - az, cz + az
    # Front, top and right plane display boxes and their displayed centers.
    for bounds, size, center in (
            ((3533, (xmin, ymax, 0.0)), (3680, (ax, -ax, ay, -ay)), (3727, (cx, cy, 0.0))),
            ((4052, (xmin, 0.0, zmin)), (4246, (ax, -ax, az, -az)), (4293, (cx, 0.0, cz))),
            ((4622, (0.0, ymax, zmax)), (4816, (az, -az, ay, -ay)), (4863, (0.0, cy, cz)))):
        for position, values in (bounds, size, center):
            pack_into(f"<{len(values)}d", output, position, *values)
    pack_into("<I", output, 5819, 102)
    return bytes(output)


def history(binding, width, height, depth):
    """Generate a complete ResolvedFeatures stream from a rectangle and attachment identities."""
    sections = {"default objects": (0, 5835, modeled_defaults(width, height, depth)),
                "sketch dimension displays": (8373, 11505, DISPLAY["encode"](width, height))}
    sections.update(PROBE["modern_records"](width, height, ORIGIN_PROJECTION_ID))
    result = bytearray()
    for title, (start, end, data) in sorted(sections.items(), key=lambda item: item[1][0]):
        if len(result) != start or len(data) != end - start:
            raise ValueError(f"Unexpected coverage for {title}")
        result.extend(data)
    if len(result) != 11904:
        raise ValueError("Incomplete generated rectangle sketch")
    result.extend(BOSS["encode"](binding, width, height, depth))
    return bytes(result)


def write(width, height, depth, schema, output):
    """Create a native rectangular blind-boss part without opening a reference model."""
    if not all(isfinite(dimension) and dimension > 0.0 for dimension in (width, height, depth)):
        raise ValueError("Expected three finite positive millimetre dimensions")
    file = Path(output)
    binding = replace(PROBE["BINDING"], owner_path=file.name, owner_title=file.stem)
    generated = history(binding, width / 1000, height / 1000, depth / 1000)
    streams = MODERN["assemble"](file.stem, width, height, depth, Path(schema), generated,
                                 boss_id=binding.boss_id, next_object_id=binding.boss_id + 1)
    MODERN["emit"](file, streams)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("schema", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("width_mm", type=float)
    parser.add_argument("height_mm", type=float)
    parser.add_argument("depth_mm", type=float)
    args = parser.parse_args()
    write(args.width_mm, args.height_mm, args.depth_mm, args.schema, args.output)


if __name__ == "__main__":
    main()
