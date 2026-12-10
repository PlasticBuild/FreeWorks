# SPDX-License-Identifier: LGPL-2.1-or-later
"""Write a known cut/pattern/mirror family from a newly created FreeCAD tree."""

from argparse import ArgumentParser
import math
from pathlib import Path
import runpy
import struct
import sys
from tempfile import TemporaryDirectory
import zlib

import FreeCAD as App

ROOT = Path(__file__).resolve().parent
CONFIG = "Contents/Config-0"
FEATURES = CONFIG + "-ResolvedFeatures"
PARTITION = CONFIG + "-Partition"
KEYWORDS = "swXmlContents/KeyWords"
PARTITION_MARKER = bytes.fromhex("231dd571da8148a2a85898b21b89ef99")


def check(condition, message):
    if not condition:
        raise ValueError(message)


def near(actual, expected):
    return math.isclose(actual, expected, rel_tol=1e-13, abs_tol=1e-14)


def set_f64(data, endian, offsets, old, new):
    for position in offsets:
        current, = struct.unpack_from(endian + "d", data, position)
        check(near(current, old), f"Unexpected native value {current} at {position}")
        struct.pack_into(endian + "d", data, position, new)


def model_values(doc):
    body, = [obj for obj in doc.Objects if obj.TypeId == "PartDesign::Body"]
    sketches = [obj for obj in doc.Objects if obj.TypeId == "Sketcher::SketchObject"]
    check(len(sketches) == 2, "Two circle sketches are required")
    pad, = [obj for obj in doc.Objects if obj.TypeId == "PartDesign::Pad"]
    cut, = [obj for obj in doc.Objects if obj.TypeId == "PartDesign::Pocket"]
    pattern, = [obj for obj in doc.Objects if obj.TypeId == "PartDesign::LinearPattern"]
    mirror = body.Tip
    check(mirror.TypeId == "PartDesign::Mirrored" and mirror.BaseFeature == pattern,
          "The mirrored cut must follow the pattern")
    supported = [*sketches, pad, cut, pattern, mirror]
    check(all(obj in supported or obj.TypeId in ("PartDesign::Line", "PartDesign::Plane")
              for obj in body.Group), "The body contains additional unsupported operations")
    check(list(mirror.Originals) == list(pattern.Originals) == [cut], "Both transforms must use the cut seed")
    x_axis = App.Vector(1, 0, 0)
    local_normal = App.Vector(0, 0, 1)
    direction = pattern.Direction[0]
    is_x_direction = direction.Name == "X_Axis" or (
        direction.TypeId == "PartDesign::Line"
        and (direction.Placement.Rotation.multVec(local_normal) - x_axis).Length < 1e-8
    )
    check(is_x_direction and not pattern.Reversed and pattern.Occurrences == 2,
          "Expected two instances along the positive X axis")
    plane = mirror.MirrorPlane[0]
    is_yz_plane = plane.Name == "YZ_Plane" or (
        plane.TypeId == "PartDesign::Plane" and abs(plane.Placement.Base.x) < 1e-8
        and abs(plane.Placement.Rotation.multVec(local_normal).dot(x_axis)) > 1 - 1e-10
    )
    check(is_yz_plane, "Expected an origin YZ mirror plane")
    check(cut.Type == "ThroughAll", "Expected a through cut")
    check(pad.Type == "Length" and not pad.Reversed and near(pad.Length.Value, 16),
          "Expected a 16 mm blind base pad")
    base_sketch = pad.Profile[0]
    cut_sketch = cut.Profile[0]
    check(base_sketch in sketches and cut_sketch in sketches and base_sketch != cut_sketch,
          "Each feature must have a distinct sketch profile")
    base, = base_sketch.Geometry
    seed, = cut_sketch.Geometry
    check(base.TypeId == seed.TypeId == "Part::GeomCircle", "Both profiles must be circles")
    check(near(base.Radius, 24) and base.Center.Length < 1e-8, "Expected a centered 24 mm base radius")
    check((seed.Center - App.Vector(5, 0, 0)).Length < 1e-8, "The seed must be centered at X=5 mm")
    radius, pitch = seed.Radius, pattern.Length.Value
    check(4 <= radius <= 4.75 and 10 <= pitch <= 13, "Radius or pitch is outside the test family")
    expected = mirror.Shape
    check(expected.isValid() and len(expected.Solids) == 1 and len(expected.Faces) == 6,
          "Expected one solid with three through holes")
    check(abs(expected.Volume - math.pi*(24**2 - 3*radius**2)*16) < 1e-6,
          "The FreeCAD topology differs from the supported fixture")
    return expected, radius, pitch


def retune(api, archive, radius_mm, pitch_mm):
    from swfiles.sw2fc import xt

    radius, pitch = radius_mm / 1000, pitch_mm / 1000
    features = bytearray(archive.streams[FEATURES].expanded)
    check(len(features) == 25741, "Unexpected mirror feature stream length")
    check(struct.unpack_from("<2d", features, 11680) == (.005, 0), "Wrong cut circle center")
    x, y = struct.unpack_from("<2d", features, 11822)
    check(near(math.hypot(x - .005, y), .004), "Wrong cut circle rim")
    ratio = radius/.004
    struct.pack_into("<2d", features, 11822, .005 + (x - .005)*ratio, y*ratio)
    set_f64(features, "<", (16987, 17376, 17400, 17546, 17570), .010, pitch)
    set_f64(features, "<", (17042,), .015, .005 + pitch)

    generator = runpy.run_path(str(ROOT / "generate-parasolid-13006-drilled-cylinder.py"))
    holes = [generator["Hole"](x, 0, radius_mm) for x in (-5, 5, 5 + pitch_mm)]
    _, geometry = generator["generate_partition"](xt, 24, 16, holes)
    encoded = zlib.compress(geometry, level=9)
    partition = (struct.pack("<I", len(encoded) + 32) + PARTITION_MARKER
                 + struct.pack("<II", len(geometry), len(encoded)) + encoded + bytes(8))

    keywords = archive.streams[KEYWORDS].expanded
    old = b'<Dimension Name="D3">0.39</Dimension>'
    check(keywords.count(old) == 1, "Unexpected pattern keywords")
    new = f'<Dimension Name="D3">{pitch_mm/25.4:.2f}</Dimension>'.encode("ascii")
    return api["rewrite_archive"](archive, {
        FEATURES: bytes(features), PARTITION: partition, KEYWORDS: keywords.replace(old, new),
    }, relocate=True)


def write_model(document, pattern, recipe, destination, *, deny_external=False):
    from swfiles.sw2fc.convert import convert

    api = runpy.run_path(str(ROOT / "standalone-feature-writer.py"))
    mirror = runpy.run_path(str(ROOT / "mirror-recipe-probe.py"))
    if deny_external:
        sys.addaudithook(mirror["guard"])
    expected, radius, pitch = model_values(document)
    with TemporaryDirectory(prefix="freeworks-native-", dir=destination.parent) as temp:
        native = Path(temp) / "mirrored-base.SLDPRT"
        mirror["apply"](api, pattern, recipe, native)
        result = retune(api, api["read_archive"](native), radius, pitch)
        checked = Path(temp) / "checked.SLDPRT"
        checked.write_bytes(result)
        decoded, _ = convert(str(checked), verbose=False)
        (_, actual, _), = decoded
        check(actual.isValid() and len(actual.Solids) == 1, "Native solid did not decode as a valid solid")
        check(expected.cut(actual).Volume + actual.cut(expected).Volume < 1e-7,
              "Decoded native solid differs from the FreeCAD model")
        with destination.open("xb") as file:
            file.write(result)
    print(f"Wrote cut R{radius:g} mm, pitch {pitch:g} mm and a mirrored cut. Generated solid matches FreeCAD.")


def main():
    parser = ArgumentParser(description=__doc__)
    for name in ("installed", "model", "native_pattern", "recipe", "destination"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    sys.path.insert(0, str(args.installed))
    write_model(App.openDocument(str(args.model)), args.native_pattern, args.recipe, args.destination,
                deny_external=True)


if __name__ == "__main__":
    main()
