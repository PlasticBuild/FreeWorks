# SPDX-License-Identifier: LGPL-2.1-or-later
"""Move the measured R10 Front-view reference diameter on its native drawing."""

from argparse import ArgumentParser
from dataclasses import dataclass
from hashlib import sha256
from math import atan2, hypot, isclose, isfinite
from pathlib import Path, PureWindowsPath
from runpy import run_path
from struct import pack_into, unpack_from
from xml.etree.ElementTree import fromstring


HERE = Path(__file__).resolve().parent
ARCHIVE_PATH = HERE.parent / "standalone-feature-writer.py"
DEFINITION = "Contents/Definition"
DISPLAY = "Contents/DisplayLists"
KEYWORDS = "swXmlContents/KeyWords"
PART_NAME = "FreeWorks-Drawing-Cylinder-R10.SLDPRT"
PART_DIGEST = "e226343a00019e2a43e37e8dbfdf621cf49468f7fa7cdebe62c7c3384da765ed"
RADIAL_DIMENSION = b"moDisplayRadialDim_c"
FRONT_LABEL = "*Front".encode("utf-16-le")
CENTER = (.1605, .1055)
RADIUS = .020
Z = -.015
ANGLE_OFFSETS = (3991, 4129, 4217, 4305, 4409, 4485, 4728)
LABEL_POINTS = (4381, 4457, 4535, 4559, 4583, 4643, 4667, 4700, 4924)
ARROW_POINTS = {4900: (RADIUS, 0), 5007: (RADIUS, 0), 5031: (-RADIUS, 0),
                5072: (RADIUS, 0), 5096: (RADIUS + .003302, -.000508),
                5120: (RADIUS + .003302, .000508)}


@dataclass(frozen=True)
class Position:
    xy: tuple[float, float]
    direction: tuple[float, float]
    distance: float
    angle: float


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def near(actual, expected):
    return isclose(actual, expected, rel_tol=0, abs_tol=1e-12)


def matches(a, b):
    return all(near(first, second) for first, second in zip(a, b, strict=True))


def stream_bytes(streams, name):
    stream = streams.get(name)
    require(stream is not None, f"Expected native drawing stream {name}")
    return bytes(stream) if isinstance(stream, (bytes, bytearray, memoryview)) else stream.expanded


def unique(data, marker):
    require(data.count(marker) == 1, f"Expected one native {marker!r} record")
    return data.index(marker)


def position(xy):
    x, y = xy
    dx, dy = x - CENTER[0], y - CENTER[1]
    distance = hypot(dx, dy)
    require(isfinite(x) and isfinite(y) and dx > 0 and dy > 0 and distance > RADIUS + .012
            and x < .287 and y < .200, "Keep the diameter outside the Front circle in the upper-right sheet quadrant")
    return Position(xy, (dx / distance, dy / distance), distance, atan2(dy, dx))


def world_point(origin, basis, local):
    ux, uy = basis
    longitudinal, transverse = local
    return (origin[0] + ux * longitudinal - uy * transverse,
            origin[1] + uy * longitudinal + ux * transverse)


def local_point(origin, basis, world):
    ux, uy = basis
    x, y = world[0] - origin[0], world[1] - origin[1]
    return (ux * x + uy * y, -uy * x + ux * y)


def check_sheet(streams, definition):
    data = stream_bytes(streams, KEYWORDS)
    root = fromstring(data[data.index(b"<?xml"):])
    sheets = root.findall("./Sheet")
    require(root.tag == "Keywords" and len(sheets) == 1, "Expected one drawing sheet")
    sheet = sheets[0]
    views = sheet.findall("./View")
    require(sheet.findtext("./PaperSize") == "A4" and float(sheet.findtext("./ScaleNumerator")) == 2
            and float(sheet.findtext("./ScaleDenominator")) == 1 and len(views) == 2
            and {view.get("Name") for view in views} == {"Fresh Front", "FreeWorks-Top01"}
            and all(view.get("Description") == "Default" and
                    PureWindowsPath(view.text).name.casefold() == PART_NAME.casefold() for view in views),
            "Expected the measured A4 Front and projected Top linked to the R10 cylinder")
    front = unique(definition, FRONT_LABEL)
    require(matches(unpack_from("<2d", definition, front - 757), CENTER)
            and near(unpack_from("<d", definition, front - 733)[0], 2),
            "Expected the measured 2:1 Front view center")


def inspect_definition(streams, definition):
    check_sheet(streams, definition)
    anchor = unique(definition, RADIAL_DIMENSION)
    require(definition[anchor - 6:anchor] == b"\xff\xff\x01\x00\x14\x00"
            and unique(definition, b"moRefDimHandle_c") == anchor + 578
            and unique(definition, b"moRefDim1E_c") == anchor + 1534
            and unique(definition, b"moDimBackupDef_c") == anchor + 2962
            and definition[anchor + 3737:anchor + 3749] == b"moCenterMark",
            "Expected the measured radial dimension, centered reference, backup and center mark records")
    x, y, z = unpack_from("<3d", definition, anchor + 440)
    old = position((x, y))
    require(near(z, Z) and all(near(unpack_from("<d", definition, anchor + at)[0], RADIUS)
                                     for at in (1609, 2424, 2682, 2982)),
            "Expected the measured Ø20 reference diameter and model Z depth")
    direction = (*old.direction, 0)
    require(matches(unpack_from("<5d", definition, anchor + 2384),
                    (*direction, old.distance / RADIUS, (old.distance - RADIUS) / 2))
            and matches(unpack_from("<3d", definition, anchor + 2578), direction),
            "Expected consistent radial direction and leader length records")
    return anchor, old


def inspect_display(data, old):
    require(len(data) == 7134 and all(near(unpack_from("<d", data, at)[0], old.angle) for at in ANGLE_OFFSETS),
            "The display does not contain the measured diameter orientation records")
    for at, local in ARROW_POINTS.items():
        require(matches(unpack_from("<3d", data, at), (*world_point(CENTER, old.direction, local), Z)),
                "The native diameter arrow no longer agrees with the center and scale")

    offsets = {}
    for at in LABEL_POINTS:
        x, y, z = unpack_from("<3d", data, at)
        local = local_point(old.xy, old.direction, (x, y))
        require(near(z, Z) and max(map(abs, local)) < .012, "The cached diameter text is no longer near its anchor")
        offsets[at] = local
    require(matches(offsets[4535], offsets[4559])
            and matches((offsets[4535][0] - offsets[4583][0], offsets[4535][1] - offsets[4583][1]), (.00155575, 0))
            and near(offsets[4924][1], 0), "Unexpected native text spacing or leader endpoint")
    return offsets


def read_position(streams):
    """Read the guarded sole reference-diameter sheet position in millimetres."""
    definition = stream_bytes(streams, DEFINITION)
    _, measured = inspect_definition(streams, definition)
    inspect_display(stream_bytes(streams, DISPLAY), measured)
    return tuple(value * 1000 for value in measured.xy)


def patch_streams(streams, position_mm):
    definition = bytearray(stream_bytes(streams, DEFINITION))
    display = bytearray(stream_bytes(streams, DISPLAY))
    anchor, before = inspect_definition(streams, definition)
    local_text = inspect_display(display, before)
    after = position(tuple(value / 1000 for value in position_mm))
    require(not matches(before.xy, after.xy), "Choose a different reference-diameter placement")

    pack_into("<2d", definition, anchor + 440, *after.xy)
    pack_into("<5d", definition, anchor + 2384, *after.direction, 0,
              after.distance / RADIUS, (after.distance - RADIUS) / 2)
    pack_into("<2d", definition, anchor + 2578, *after.direction)
    for at in ANGLE_OFFSETS:
        pack_into("<d", display, at, after.angle)
    for at, local in ARROW_POINTS.items():
        pack_into("<2d", display, at, *world_point(CENTER, after.direction, local))
    for at, local in local_text.items():
        pack_into("<2d", display, at, *world_point(after.xy, after.direction, local))
    return {DEFINITION: bytes(definition), DISPLAY: bytes(display)}


def write_diameter(source, output, position_mm, *, archive_api=None, model_digest=PART_DIGEST):
    """Save the moved native drawing with its original link to an adjacent model."""
    source, output = Path(source), Path(output)
    require(source.suffix.casefold() == output.suffix.casefold() == ".slddrw" and not output.exists()
            and source.resolve() != output.resolve(), "Choose a new SLDDRW destination")
    model = source.with_name(PART_NAME)
    target_model = output.with_name(PART_NAME)
    require(model.is_file() and sha256(model.read_bytes()).hexdigest() == model_digest,
            "The qualified adjacent R10 cylinder changed during the edit")
    require(not target_model.exists() or target_model.read_bytes() == model.read_bytes(),
            "The destination has a different model with the drawing's native reference name")
    api = run_path(str(ARCHIVE_PATH)) if archive_api is None else archive_api
    archive = api["read_archive"](source)
    replacements = patch_streams(archive.streams, position_mm)
    try:
        result = api["rewrite_archive"](archive, replacements)
    except api["ArchiveError"] as exc:
        if "will not fit" not in str(exc):
            raise
        result = api["rewrite_archive"](archive, replacements, relocate=True)
    checked = api["parse_archive"](result)
    require(tuple(checked.streams) == tuple(archive.streams)
            and all(item.expanded == replacements.get(name, archive.streams[name].expanded)
                    for name, item in checked.streams.items()), "The rewritten drawing did not read back exactly")
    actual = read_position(checked.streams)
    require(matches(actual, position_mm), "The diameter placement did not read back at the requested coordinates")
    require(source.read_bytes() == archive.data, "The original native drawing changed during the edit")
    with output.open("xb") as destination:
        destination.write(result)
    return actual


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("position_mm", type=float, nargs=2, metavar=("X_MM", "Y_MM"))
    arguments = parser.parse_args()
    result = write_diameter(**vars(arguments))
    print(f"Diameter at ({result[0]:g}, {result[1]:g}) mm. SHA-256 {sha256(arguments.output.read_bytes()).hexdigest()}")
