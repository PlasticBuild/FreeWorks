# SPDX-License-Identifier: LGPL-2.1-or-later
"""Re-encode the driving gap in the measured planar SOLIDWORKS assembly layout."""

from argparse import ArgumentParser
import math
from pathlib import Path
import re
import runpy
import struct
import sys
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape


MATES = "Contents/Config-0-MatesList"
CONFIG = "Contents/Config-0"
FEATURES = "Contents/Config-0-ResolvedFeatures"
COMPONENTS = "swXmlContents/COMPINSTANCETREE"
IDENTITY = "1 0 0 0 0 1 0 0 0 0 1 0 0 0"
FIXED_PART = "FreeWorks-Mate-Fixed-R10"
MOVING_PART = "FreeWorks-Mate-Moving-R12"


def deny(event, _args):
    if event.startswith(("subprocess.", "socket.", "ctypes.", "winreg.", "os.exec", "os.spawn")):
        raise RuntimeError(f"External operation blocked: {event}")


def require(value, reason):
    if not value:
        raise ValueError(reason)


def number(data, offset):
    return struct.unpack_from("<d", data, offset)[0]


def patch_values(data, positions, old, new):
    for offset in positions:
        require(math.isclose(number(data, offset), old, abs_tol=1e-13, rel_tol=1e-12),
                f"Unexpected field at {offset}")
        struct.pack_into("<d", data, offset, new)


def scalar_offsets(data, value):
    return tuple(match.start() for match in re.finditer(re.escape(struct.pack("<d", value)), data))


def gap_fields(data):
    require(data[4:6] == b"\x03\x00" and b"moMateCoincident" in data,
            "Unsupported planar mate list")
    classes = (b"moMateDistanceDim_c", b"moDisplayDistanceDim_c", b"ParallelPlaneDistanceDim_c")
    require(all(data.count(name) == 1 for name in classes), "Unrecognized distance mate classes")
    declaration, display, annotation = (data.index(name) for name in classes)
    require(declaration < display < annotation, "Unexpected distance record order")
    primary = annotation + 87
    require(data[primary - 26:primary - 22] == b"D\x001\x00", "Missing named D1 value")
    old_gap = number(data, primary)
    require(math.isfinite(old_gap) and .020 <= old_gap <= .040, "Unsupported initial gap")
    positive = scalar_offsets(data, old_gap)
    negative = scalar_offsets(data, -old_gap)
    require(len(positive) == 24 and len(negative) == 4
            and positive[-4:] == (primary, primary + 47, primary + 559, primary + 583)
            and negative == (display - 71, primary + 228, primary + 389, primary + 413),
            "Unexpected distance field roles")
    return old_gap, positive, negative


def _format(value):
    return f"{value:.12g}"


def patch_components(data, old_gap, new_gap, stamp, *, relative_parts=False):
    xml = ET.fromstring(data)
    refs = [item for item in xml.iter() if item.tag.endswith("}swReference")]
    require(len(refs) == 2, "Expected two native component instances")
    fixed = [item for item in refs if item.get("swName") == FIXED_PART]
    moving = [item for item in refs if item.get("swName") == MOVING_PART]
    require(len(fixed) == len(moving) == 1, "Unexpected assembly component identities")
    fixed = fixed[0]
    moving = moving[0]
    require(fixed.get("swTransform") == f"{IDENTITY} 0 1", "Root component is no longer at origin")
    old_transform = moving.get("swTransform")
    require(old_transform == f"{IDENTITY} {_format(old_gap)} 1", "Cached moving pose differs from the mate")
    require(int(moving.get("swTransformStamp")) == stamp, "Transform stamp disagrees with Config-0")

    old_bbox = f"-0.012 -0.012 0 0.012 0.012 {_format(old_gap + .015)}"
    new_bbox = f"-0.012 -0.012 0 0.012 0.012 {_format(new_gap + .015)}"
    old_span = f'swTransform="{old_transform}" swTransformStamp="{stamp}"'.encode("ascii")
    new_span = f'swTransform="{IDENTITY} {_format(new_gap)} 1" swTransformStamp="{stamp + 1}"'.encode("ascii")
    old_box = f'swBoundingBox="{old_bbox}"'.encode("ascii")
    new_box = f'swBoundingBox="{new_bbox}"'.encode("ascii")
    require(data.count(old_span) == data.count(old_box) == 1, "Cannot replace a unique placement and assembly bbox")
    edited = data.replace(old_span, new_span).replace(old_box, new_box)
    if relative_parts:
        paths = {
            item.get("swPath", "") for item in xml.iter()
            if item.tag.endswith("}swFile") and item.get("swDocType") == "PART"
        }
        by_leaf = {path.replace("\\", "/").rsplit("/", 1)[-1]: path for path in paths}
        require(set(by_leaf) == {FIXED_PART + ".SLDPRT", MOVING_PART + ".SLDPRT"},
                "Unexpected filenames in the two-component distance layout")
        for leaf, path in by_leaf.items():
            old_path = escape(path, {'"': "&quot;"})
            old_reference = f'swPath="{old_path}"'.encode("utf-8")
            require(edited.count(old_reference) == 1, "Ambiguous component path")
            edited = edited.replace(old_reference, f'swPath="./{leaf}"'.encode("ascii"))
    require(ET.fromstring(edited).tag == xml.tag, "Invalid edited component XML")
    return edited


def edit_streams(archive, new_gap, *, relative_parts=False):
    mates = bytearray(archive.streams[MATES].expanded)
    old_gap, positive, negative = gap_fields(mates)
    require(math.isfinite(new_gap) and .020 <= new_gap <= .040, "Unsupported new gap")
    patch_values(mates, positive, old_gap, new_gap)
    patch_values(mates, negative, -old_gap, -new_gap)

    config = bytearray(archive.streams[CONFIG].expanded)
    feature = bytearray(archive.streams[FEATURES].expanded)
    require(len(feature) == 5292, "Unexpected resolved history size")
    pose, = scalar_offsets(config, old_gap)
    bias = pose - 1283
    require(len(config) == 25177 + bias and abs(bias) < 512, "Unexpected configuration placement layout")
    old_z, new_z = old_gap + .015, new_gap + .015
    old_center, new_center = old_z / 2, new_z / 2
    old_extent, new_extent = old_center / 10 * 11, new_center / 10 * 11
    stamp_at = 1419 + bias
    stamp, = struct.unpack_from("<I", config, stamp_at)
    patch_values(config, (pose,), old_gap, new_gap)
    patch_values(config, (3559 + bias, 3640 + bias), old_center, new_center)
    patch_values(config, (3583 + bias, 3664 + bias), old_z, new_z)
    patch_values(config, (3615 + bias, 3696 + bias),
                 math.hypot(.012, .012, old_center), math.hypot(.012, .012, new_center))
    struct.pack_into("<I", config, stamp_at, stamp + 1)
    for offsets, old, new in (
        ((3331,), old_center - old_extent, new_center - new_extent),
        ((3525, 4079), old_extent, new_extent),
        ((3533, 4087), -old_extent, -new_extent),
        ((3572, 4142), old_center, new_center),
        ((3901,), old_center + old_extent, new_center + new_extent),
    ):
        patch_values(feature, offsets, old, new)
    xml = patch_components(archive.streams[COMPONENTS].expanded, old_gap, new_gap, stamp,
                           relative_parts=relative_parts)
    return {MATES: bytes(mates), CONFIG: bytes(config), FEATURES: bytes(feature), COMPONENTS: xml}


def write_assembly(source, output, gap_mm, streams=None, *, relative_parts=False):
    helper = Path(__file__).resolve().parents[1] / "standalone-feature-writer.py"
    api = runpy.run_path(str(helper))
    archive = api["read_archive"](source)
    replacements = edit_streams(archive, gap_mm / 1000, relative_parts=relative_parts)
    if streams is not None:
        replacements = {name: replacements[name] for name in streams}
    data = api["rewrite_archive"](archive, replacements, relocate=True)
    with output.open("xb") as destination:
        destination.write(data)
    return len(data)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("gap_mm", type=float)
    parser.add_argument("--stream", action="append", choices=(MATES, CONFIG, FEATURES, COMPONENTS))
    args = parser.parse_args()
    sys.addaudithook(deny)
    size = write_assembly(args.source, args.output, args.gap_mm, args.stream)
    print(f"Wrote {size} bytes with requested distance {args.gap_mm:g} mm")


if __name__ == "__main__":
    main()
