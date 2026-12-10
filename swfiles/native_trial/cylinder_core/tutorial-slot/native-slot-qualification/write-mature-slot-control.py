"""Write the independently generated v17000 centerpoint straight-slot control."""

from argparse import ArgumentParser
from math import hypot, isfinite
from pathlib import Path
from runpy import run_path
from struct import pack_into
import sys


HERE = Path(__file__).resolve().parent
WORK = HERE.parents[1]
PREVIOUS = run_path(str(HERE.parent / "standalone-slot-core/write-slot-part.py"))
CODEC = run_path(str(WORK / "drawing-native-records/encode-right-view.py"))
FIELDS = run_path(str(HERE / "mature-slot-fields.py"))
RF = "Contents/Config-0-ResolvedFeatures"
HEADER = "Contents/Config-0-ModelHeader"
MEASURES = (24, 5, 17.75)


def sketch_and_boss_values(span, radius, depth):
    """The common short RF layout's model coordinates, parameters and display copies."""
    u, r, d = span / 2, radius, depth
    x, y, z = (span + 2 * r) * .55, 2 * r * .55, d * .55
    return (
        ((3533, 3688, 4052, 4254), -x), ((3680, 4246), x),
        ((3541, 3696, 4630, 4832), y), ((3704, 4840), -y),
        ((4068,), d / 2 - z), ((4262, 4816), z), ((4270, 4824), -z),
        ((4309, 4879), d / 2), ((4638,), d / 2 + z),
        ((6118, 7045, 7384, 9596, 9620, 9644, 9668, 11061, 11085, 14991), -u),
        ((6286, 7222, 7546, 11109, 11133, 14794, 14818), u),
        ((7053, 7230, 9604, 9628), r), ((7392, 7554, 9652, 9676), -r),
        ((8263, 9814, 9838), 2 * r), ((8404, 11279, 11303), span),
        ((14763, 14834, 15322, 15346), d), ((15160, 15184), -d),
    )


def adapt(data, name, dimensions):
    if dimensions == MEASURES:
        return
    span, radius, depth = (value / 1000 for value in dimensions)
    if name == RF:
        for offsets, value in sketch_and_boss_values(span, radius, depth):
            for offset in offsets:
                pack_into("<d", data, offset, value)
    else:
        x = span / 2 + radius
        pack_into("<8d", data, 2457, depth / 2, x, radius, depth, -x, -radius, 0,
                  hypot(x, radius, depth / 2))


def records(values, dimensions=MEASURES):
    output = {}
    for name, (size, fields) in FIELDS["RECORDS"].items():
        slots = FIELDS["TEXT"][name]
        placeholders = {key: " " * width for _, key, width in slots}
        data = bytearray(CODEC["emit_fields"](size, fields, strings=placeholders))
        adapt(data, name, dimensions)
        for at, key, width in reversed(slots):
            data[at:at + 4 + width * 2] = CODEC["archive_string"](values[key])
        output[name] = bytes(data)
    return output


def write(output, schema, span=24, radius=5, depth=17.75, *, original_header=False, relative_owner=False):
    output = output.resolve()
    dimensions = (span, radius, depth)
    if not all(isfinite(value) and value > 0 for value in dimensions):
        raise ValueError("Expected finite positive span, radius, and blind pad depth")
    streams = PREVIOUS["assemble"](output.stem, *dimensions, schema)
    identity = {"author": "FWAuth",
                "model_path": output.name if relative_owner else str(output), "model_title": output.stem}
    qualified = records(identity, dimensions)
    if original_header:
        del qualified[HEADER]
    streams.update(qualified)
    streams["swXmlContents/KeyWords"] = PREVIOUS["ARCHIVE"]["keywords"](
        output.name, span, 2 * radius, depth, 26, 34
    )
    PREVIOUS["ARCHIVE"]["emit"](output, streams)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--schema", type=Path, default=PREVIOUS["SCHEMA"])
    parser.add_argument("--span", type=float, default=MEASURES[0])
    parser.add_argument("--radius", type=float, default=MEASURES[1])
    parser.add_argument("--depth", type=float, default=MEASURES[2])
    parser.add_argument("--original-header", action="store_true")
    parser.add_argument("--relative-owner", action="store_true")
    sys.addaudithook(PREVIOUS["SLOT_SOLID"]["CYLINDER"]["block_cad_sources"])
    write(**vars(parser.parse_args()))
